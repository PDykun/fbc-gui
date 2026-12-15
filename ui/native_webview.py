import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtWidgets import QApplication, QTextEdit, QVBoxLayout, QWidget

from core.config import atomic_write_text
from core.css_preview import VALID_FONT_EXTENSIONS
from core.logger import get_logger

logger = get_logger("native_webview")
_ACTIVE_PREVIEW_TEMP_DIRS = set()


def _register_preview_temp_dir(path):
    if path:
        _ACTIVE_PREVIEW_TEMP_DIRS.add(path)


def _cleanup_preview_temp_dir(path):
    if not path:
        return
    _ACTIVE_PREVIEW_TEMP_DIRS.discard(path)
    if os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)


@atexit.register
def _cleanup_all_preview_temp_dirs():
    for path in list(_ACTIVE_PREVIEW_TEMP_DIRS):
        _cleanup_preview_temp_dir(path)


def _stage_isolated_preview(temp_dir, html_text, base_dir=""):
    """Пишет HTML-превью и копирует только файлы шрифтов в изолированный временный каталог."""
    os.makedirs(temp_dir, exist_ok=True)
    staged_html = html_text
    if base_dir and os.path.isdir(base_dir):
        fonts_src = os.path.join(base_dir, "fonts")
        if not os.path.isdir(fonts_src) and os.path.basename(os.path.normpath(base_dir)) == "fonts":
            fonts_src = base_dir
        if os.path.isdir(fonts_src):
            fonts_dst = os.path.join(temp_dir, "fonts")
            os.makedirs(fonts_dst, exist_ok=True)
            for fname in os.listdir(fonts_src):
                if not fname.lower().endswith(VALID_FONT_EXTENSIONS):
                    continue
                src_fp = os.path.join(fonts_src, fname)
                dst_fp = os.path.join(fonts_dst, fname)
                if not os.path.isfile(src_fp):
                    continue
                try:
                    if (not os.path.isfile(dst_fp)) or os.path.getsize(dst_fp) != os.path.getsize(src_fp):
                        shutil.copy2(src_fp, dst_fp)
                except OSError:
                    continue
            src_uri = Path(fonts_src).resolve().as_uri().rstrip("/")
            dst_uri = Path(fonts_dst).resolve().as_uri().rstrip("/")
            if src_uri != dst_uri:
                staged_html = staged_html.replace(src_uri, dst_uri)
    render_path = os.path.join(temp_dir, "preview.html")
    atomic_write_text(render_path, staged_html)
    return render_path, temp_dir


class FallbackTextPreviewWidget(QTextEdit):
    """Резервный виджет предпросмотра на базе QTextEdit."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setStyleSheet(
            "background-color: #FDFBF7; color: #222222; border-radius: 10px; padding: 20px;"
        )

    def set_preview_html(self, html_text, base_dir=""):
        self.setHtml(html_text)


class MacOSWKWebViewWidget(QWidget):
    """Нативный macOS WKWebView (WebKit) через PyObjC, встроенный как Cocoa subview в QWidget."""

    def __init__(self, parent=None):
        app = QApplication.instance()
        if app is None or app.platformName() != "cocoa":
            raise RuntimeError(
                f"WKWebView требует Qt platform 'cocoa', текущий: {app.platformName() if app else None}"
            )

        import objc
        from AppKit import NSViewHeightSizable, NSViewWidthSizable
        from Foundation import NSURL, NSMakeRect
        from WebKit import WKWebsiteDataStore, WKWebView, WKWebViewConfiguration

        self._objc = objc
        self._NSURL = NSURL
        self._attached = False
        self._pending_html = None
        self._pending_base_dir = ""
        self._render_path = None
        self._preview_temp_dir = None

        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)

        cfg = WKWebViewConfiguration.alloc().init()
        try:
            cfg.setWebsiteDataStore_(WKWebsiteDataStore.nonPersistentDataStore())
        except Exception as e:
            raise RuntimeError(f"Не удалось задать nonPersistentDataStore для WKWebView (fail-closed): {e}") from e

        js_disabled = False
        try:
            prefs = cfg.defaultWebpagePreferences()
            if prefs is not None and hasattr(prefs, "setAllowsContentJavaScript_"):
                prefs.setAllowsContentJavaScript_(False)
                js_disabled = True
        except Exception as e:
            logger.debug("Не удалось отключить JS через defaultWebpagePreferences: %s", e)
        if not js_disabled:
            try:
                legacy_prefs = cfg.preferences()
                if legacy_prefs is not None and hasattr(legacy_prefs, "setJavaScriptEnabled_"):
                    legacy_prefs.setJavaScriptEnabled_(False)
                    js_disabled = True
            except Exception as e:
                logger.debug("Не удалось отключить JS через legacy WKPreferences: %s", e)
        if not js_disabled:
            raise RuntimeError("Не удалось гарантированно отключить JavaScript в WKWebView (fail-closed)")

        self._wk_view = WKWebView.alloc().initWithFrame_configuration_(
            NSMakeRect(0, 0, max(100, self.width()), max(100, self.height())),
            cfg,
        )
        self._wk_view.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
        self._nav_delegate = self._install_navigation_delegate(objc)
        if self._nav_delegate is None:
            raise RuntimeError("Не удалось установить WKNavigationDelegate для WKWebView (fail-closed)")

    def _install_navigation_delegate(self, objc):
        """Устанавливает WKNavigationDelegate, разрешающий только локальный предпросмотр (about:blank и temp-каталог)."""
        try:
            from Foundation import NSObject
            from WebKit import WKNavigationActionPolicyAllow, WKNavigationActionPolicyCancel
        except Exception:
            return None

        widget_ref = self

        class _PreviewWKNavigationDelegate(NSObject):
            def webView_decidePolicyForNavigationAction_decisionHandler_(self, _wv, nav_action, handler):
                try:
                    req = nav_action.request()
                    url = req.URL() if req is not None else None
                    scheme = str(url.scheme() or "").lower() if url is not None else ""
                    abs_str = str(url.absoluteString() or "") if url is not None else ""
                    if abs_str == "about:blank":
                        handler(WKNavigationActionPolicyAllow)
                        return
                    if scheme == "file":
                        target_path = os.path.realpath(str(url.path() or ""))
                        root_dir = getattr(widget_ref, "_preview_temp_dir", None)
                        if root_dir:
                            real_root = os.path.realpath(root_dir)
                            if target_path == real_root or target_path.startswith(real_root + os.sep):
                                handler(WKNavigationActionPolicyAllow)
                                return
                    handler(WKNavigationActionPolicyCancel)
                except Exception:
                    handler(WKNavigationActionPolicyCancel)

        try:
            delegate = _PreviewWKNavigationDelegate.alloc().init()
            self._wk_view.setNavigationDelegate_(delegate)
            return delegate
        except Exception as e:
            logger.debug("Не удалось установить WKNavigationDelegate: %s", e)
            return None

    def _get_host_nsview(self):
        wid = int(self.winId())
        if wid <= 0x10000:
            return None
        return self._objc.objc_object(c_void_p=wid)

    def _attach_to_native_host(self):
        if getattr(self, "_attached", False):
            return
        try:
            host_view = self._get_host_nsview()
            if host_view is None:
                return
            host_view.addSubview_(self._wk_view)
            self._wk_view.setFrame_(host_view.bounds())
            self._attached = True
        except Exception as e:
            logger.warning("Не удалось прикрепить WKWebView к NSView: %s", e)

    def _detach_native_view(self, *args):
        if getattr(self, "_attached", False):
            try:
                self._wk_view.removeFromSuperview()
            except Exception as e:
                logger.debug("Ошибка отсоединения WKWebView от superview: %s", e)
            self._attached = False
        self._render_path = None
        _cleanup_preview_temp_dir(getattr(self, "_preview_temp_dir", None))
        self._preview_temp_dir = None

    def showEvent(self, event):
        super().showEvent(event)
        if not hasattr(self, "_wk_view"):
            return
        self._attach_to_native_host()
        self._sync_frame()
        if getattr(self, "_pending_html", None) is not None:
            html_text, base_dir = self._pending_html, self._pending_base_dir
            self._pending_html = None
            self.set_preview_html(html_text, base_dir)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_frame()

    def closeEvent(self, event):
        self._detach_native_view()
        super().closeEvent(event)

    def _sync_frame(self):
        if not getattr(self, "_attached", False) or not hasattr(self, "_wk_view"):
            return
        try:
            host_view = self._get_host_nsview()
            if host_view is not None:
                self._wk_view.setFrame_(host_view.bounds())
        except Exception as e:
            logger.debug("Ошибка синхронизации размеров WKWebView: %s", e)

    def set_preview_html(self, html_text, base_dir=""):
        if not self._attached:
            self._attach_to_native_host()
        if not self._attached:
            self._pending_html = html_text
            self._pending_base_dir = base_dir
            return
        try:
            if not self._preview_temp_dir or not os.path.isdir(self._preview_temp_dir):
                self._preview_temp_dir = tempfile.mkdtemp(prefix="fbc_preview_")
                _register_preview_temp_dir(self._preview_temp_dir)
            render_path, read_root = _stage_isolated_preview(self._preview_temp_dir, html_text, base_dir)
            self._render_path = render_path
            file_url = self._NSURL.fileURLWithPath_(os.path.abspath(render_path))
            dir_url = self._NSURL.fileURLWithPath_isDirectory_(os.path.abspath(read_root), True)
            self._wk_view.loadFileURL_allowingReadAccessToURL_(file_url, dir_url)
            return
        except Exception as e:
            logger.warning("WKWebView loadFileURL fallback: %s", e)

        self._wk_view.loadHTMLString_baseURL_(html_text, None)


class WindowsWebView2Widget(QWidget):
    """Нативный Windows Microsoft Edge WebView2 через лёгкую обёртку qtwebview2."""

    def __init__(self, parent=None):
        import inspect

        import qtwebview2

        widget_cls = (
            getattr(qtwebview2, "QtWebView", None)
            or getattr(qtwebview2, "WebView2Widget", None)
            or getattr(qtwebview2, "QWebView2", None)
        )
        if widget_cls is None:
            raise ImportError("Не найден класс виджета в qtwebview2")

        super().__init__(parent)
        self._render_path = None
        self._preview_temp_dir = None
        self._webview_profile_dir = tempfile.mkdtemp(prefix="fbc_webview2_profile_")
        _register_preview_temp_dir(self._webview_profile_dir)
        self._fallback_view = None
        self.using_fallback = False
        self._nav_guard_installed = False
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)

        self._wv = self._create_isolated_webview(widget_cls, inspect)
        if self._disable_javascript() and self._install_navigation_guard():
            self._layout.addWidget(self._wv)
        else:
            self._activate_fallback()

    def _create_isolated_webview(self, widget_cls, inspect_mod):
        """Создаёт экземпляр WebView2 с изолированным временным userDataFolder."""
        profile_dir = self._webview_profile_dir
        prev_env = os.environ.get("WEBVIEW2_USER_DATA_FOLDER")
        os.environ["WEBVIEW2_USER_DATA_FOLDER"] = profile_dir
        try:
            kwargs = {}
            try:
                sig = inspect_mod.signature(widget_cls.__init__)
                for pname in ("user_data_folder", "userDataFolder", "profile_dir"):
                    if pname in sig.parameters:
                        kwargs[pname] = profile_dir
                        break
            except (TypeError, ValueError):
                pass
            wv = widget_cls(self, **kwargs) if kwargs else widget_cls(self)
            for setter in ("set_user_data_folder", "setUserDataFolder"):
                fn = getattr(wv, setter, None)
                if callable(fn):
                    try:
                        fn(profile_dir)
                    except Exception:
                        pass
                    break
            return wv
        finally:
            if prev_env is None:
                os.environ.pop("WEBVIEW2_USER_DATA_FOLDER", None)
            else:
                os.environ["WEBVIEW2_USER_DATA_FOLDER"] = prev_env

    def _is_url_allowed(self, url_obj):
        if url_obj is None:
            return False
        raw = url_obj.toString() if isinstance(url_obj, QUrl) else str(url_obj)
        if raw.strip().lower() == "about:blank":
            return True
        return _is_preview_url_allowed(url_obj, self._preview_temp_dir)

    def _handle_navigation_event(self, event):
        url_obj = None
        if isinstance(event, (str, QUrl)):
            url_obj = event
        else:
            for attr in ("uri", "url", "requestUrl"):
                val = getattr(event, attr, None)
                if callable(val):
                    try:
                        val = val()
                    except Exception:
                        val = None
                if val:
                    url_obj = val
                    break
        allowed = self._is_url_allowed(url_obj)
        if not allowed and not isinstance(event, (str, QUrl)):
            if hasattr(event, "cancel"):
                try:
                    event.cancel = True
                except Exception:
                    pass
            elif callable(getattr(event, "setCancel", None)):
                event.setCancel(True)
            elif callable(getattr(event, "reject", None)):
                event.reject()
        return allowed

    def _install_navigation_guard(self):
        """Устанавливает перехватчик навигации WebView2; при отсутствии API возвращает False (fail-closed)."""
        if self._wv is None:
            return False
        if self._nav_guard_installed:
            return True
        try:
            for method_name in ("set_navigation_filter", "setNavigationFilter"):
                fn = getattr(self._wv, method_name, None)
                if callable(fn):
                    fn(self._is_url_allowed)
                    self._nav_guard_installed = True
                    return True
            for method_name in ("add_navigation_starting", "addNavigationStarting"):
                fn = getattr(self._wv, method_name, None)
                if callable(fn):
                    fn(self._handle_navigation_event)
                    self._nav_guard_installed = True
                    return True
            for sig_name in ("navigationStarting", "navigation_starting"):
                sig = getattr(self._wv, sig_name, None)
                if sig is not None and callable(getattr(sig, "connect", None)):
                    sig.connect(self._handle_navigation_event)
                    self._nav_guard_installed = True
                    return True
            logger.warning(
                "API фильтрации навигации в WebView2 (%s) не найден; переключение на безопасный fallback (QTextEdit)",
                type(self._wv).__name__,
            )
            return False
        except Exception as e:
            logger.warning(
                "Не удалось установить фильтр навигации в WebView2 (%s); переключение на безопасный fallback (QTextEdit)",
                e,
            )
            return False

    def _activate_fallback(self):
        """Переключает виджет предпросмотра на безопасный FallbackTextPreviewWidget (QTextEdit)."""
        wv = getattr(self, "_wv", None)
        if wv is not None:
            try:
                self._layout.removeWidget(wv)
            except Exception:
                pass
            try:
                if hasattr(wv, "hide"):
                    wv.hide()
                if hasattr(wv, "close"):
                    wv.close()
                if hasattr(wv, "deleteLater"):
                    wv.deleteLater()
            except Exception as e:
                logger.debug("Ошибка освобождения WebView2 при переходе на fallback: %s", e)
            self._wv = None
        _cleanup_preview_temp_dir(getattr(self, "_webview_profile_dir", None))
        self._webview_profile_dir = None
        if self._fallback_view is None:
            self._fallback_view = FallbackTextPreviewWidget(self)
            self._layout.addWidget(self._fallback_view)
        self.using_fallback = True

    def _detach_native_view(self, *args):
        wv = getattr(self, "_wv", None)
        if wv is not None:
            try:
                if hasattr(wv, "close"):
                    wv.close()
            except Exception as e:
                logger.debug("Ошибка закрытия встроенного webview: %s", e)
        self._render_path = None
        _cleanup_preview_temp_dir(getattr(self, "_preview_temp_dir", None))
        self._preview_temp_dir = None
        _cleanup_preview_temp_dir(getattr(self, "_webview_profile_dir", None))
        self._webview_profile_dir = None

    def closeEvent(self, event):
        self._detach_native_view()
        super().closeEvent(event)

    def _disable_javascript(self):
        """Отключает выполнение JavaScript в WebView2; возвращает False и логирует WARNING, если API недоступен."""
        if self._wv is None:
            return False
        try:
            if hasattr(self._wv, "set_script_enabled"):
                self._wv.set_script_enabled(False)
                return True
            if hasattr(self._wv, "setJavascriptEnabled"):
                self._wv.setJavascriptEnabled(False)
                return True
            settings = self._wv.settings() if callable(getattr(self._wv, "settings", None)) else getattr(self._wv, "settings", None)
            if settings is not None:
                if hasattr(settings, "IsScriptEnabled"):
                    settings.IsScriptEnabled = False
                    return True
                if hasattr(settings, "set_is_script_enabled"):
                    settings.set_is_script_enabled(False)
                    return True
                if hasattr(settings, "setJavascriptEnabled"):
                    settings.setJavascriptEnabled(False)
                    return True
            logger.warning(
                "API отключения JavaScript в WebView2 (%s) не найден; переключение на безопасный fallback (QTextEdit)",
                type(self._wv).__name__,
            )
            return False
        except Exception as e:
            logger.warning(
                "Не удалось отключить JavaScript в WebView2 (%s); переключение на безопасный fallback (QTextEdit)",
                e,
            )
            return False

    def set_preview_html(self, html_text, base_dir=""):
        if self.using_fallback or not self._disable_javascript() or not self._install_navigation_guard():
            if not self.using_fallback:
                self._activate_fallback()
            self._fallback_view.set_preview_html(html_text, base_dir)
            return
        try:
            if not self._preview_temp_dir or not os.path.isdir(self._preview_temp_dir):
                self._preview_temp_dir = tempfile.mkdtemp(prefix="fbc_preview_")
                _register_preview_temp_dir(self._preview_temp_dir)
            render_path, _read_root = _stage_isolated_preview(self._preview_temp_dir, html_text, base_dir)
            self._render_path = render_path
            file_url = QUrl.fromLocalFile(os.path.abspath(render_path)).toString()
            if hasattr(self._wv, "load"):
                self._wv.load(QUrl.fromLocalFile(os.path.abspath(render_path)))
                return
            if hasattr(self._wv, "setUrl"):
                self._wv.setUrl(QUrl.fromLocalFile(os.path.abspath(render_path)))
                return
            if hasattr(self._wv, "navigate"):
                self._wv.navigate(file_url)
                return
        except Exception as e:
            logger.warning("WebView2 file load fallback: %s", e)

        if hasattr(self._wv, "setHtml"):
            self._wv.setHtml(html_text)
        elif hasattr(self._wv, "load_html"):
            self._wv.load_html(html_text)
        elif hasattr(self._wv, "navigate_to_string"):
            self._wv.navigate_to_string(html_text)


def _is_preview_url_allowed(url_obj, allowed_dir):
    """Разрешает для изолированного превью только data: и file:// внутри allowed_dir."""
    if url_obj is None:
        return False
    if isinstance(url_obj, str):
        qurl = QUrl(url_obj)
    else:
        qurl = url_obj
    scheme = str(qurl.scheme() or "").strip().lower()
    if scheme == "data":
        return True
    if scheme == "file":
        if not allowed_dir:
            return False
        local_path = qurl.toLocalFile()
        if not local_path:
            return False
        try:
            real_target = os.path.realpath(local_path)
            real_root = os.path.realpath(allowed_dir)
            return os.path.commonpath([real_target, real_root]) == real_root
        except ValueError:
            return False
    return False


class QtWebEnginePreviewWidget(QWidget):
    """Опциональная обёртка для QWebEngineView, если пакет PyQt6-WebEngine установлен."""

    def __init__(self, parent=None):
        from PyQt6.QtWebEngineCore import (
            QWebEnginePage,
            QWebEngineProfile,
            QWebEngineSettings,
            QWebEngineUrlRequestInterceptor,
        )
        from PyQt6.QtWebEngineWidgets import QWebEngineView

        super().__init__(parent)
        self._render_path = None
        self._preview_temp_dir = None

        class _PreviewUrlRequestInterceptor(QWebEngineUrlRequestInterceptor):
            def __init__(self, interceptor_parent=None):
                super().__init__(interceptor_parent)
                self._allowed_dir = None

            def set_allowed_dir(self, path):
                self._allowed_dir = os.path.abspath(path) if path else None

            def interceptRequest(self, info):
                if not _is_preview_url_allowed(info.requestUrl(), self._allowed_dir):
                    info.block(True)

        # Выделенный off-the-record профиль без хранения cookies/кэша и с перехватом сетевых/файловых запросов
        self._profile = QWebEngineProfile(self)
        self._interceptor = _PreviewUrlRequestInterceptor(self._profile)
        self._profile.setUrlRequestInterceptor(self._interceptor)

        self._view = QWebEngineView(self)
        self._page = QWebEnginePage(self._profile, self._view)
        self._view.setPage(self._page)

        settings = self._page.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, False)
        if hasattr(QWebEngineSettings.WebAttribute, "LocalContentCanAccessRemoteUrls"):
            settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._view)

    def _detach_native_view(self, *args):
        interceptor = getattr(self, "_interceptor", None)
        if interceptor is not None:
            interceptor.set_allowed_dir(None)
        self._render_path = None
        _cleanup_preview_temp_dir(getattr(self, "_preview_temp_dir", None))
        self._preview_temp_dir = None

    def closeEvent(self, event):
        self._detach_native_view()
        super().closeEvent(event)

    def set_preview_html(self, html_text, base_dir=""):
        try:
            if not self._preview_temp_dir or not os.path.isdir(self._preview_temp_dir):
                self._preview_temp_dir = tempfile.mkdtemp(prefix="fbc_preview_")
                _register_preview_temp_dir(self._preview_temp_dir)
            self._interceptor.set_allowed_dir(self._preview_temp_dir)
            render_path, _read_root = _stage_isolated_preview(self._preview_temp_dir, html_text, base_dir)
            self._render_path = render_path
            self._view.setUrl(QUrl.fromLocalFile(os.path.abspath(render_path)))
            return
        except Exception as e:
            logger.warning("QtWebEngine isolated preview fallback: %s", e)
        self._view.setHtml(html_text)


def create_preview_widget(parent=None):
    """
    Создаёт лучший доступный виджет предпросмотра и возвращает (widget, engine_kind):
    - macOS: 'wkwebview' (нативный WebKit)
    - Windows: 'webview2' (нативный Edge WebView2 через qtwebview2)
    - fallback: 'webengine' (если установлен PyQt6-WebEngine) -> 'fallback' (QTextEdit)
    """
    if sys.platform == "darwin":
        try:
            return MacOSWKWebViewWidget(parent), "wkwebview"
        except Exception as e:
            logger.warning("Не удалось инициализировать macOS WKWebView: %s", e)

    if sys.platform == "win32":
        try:
            wv_widget = WindowsWebView2Widget(parent)
            if wv_widget.using_fallback:
                wv_widget.close()
                wv_widget.deleteLater()
                return FallbackTextPreviewWidget(parent), "fallback"
            return wv_widget, "webview2"
        except Exception as e:
            logger.warning("Не удалось инициализировать Windows Edge WebView2: %s", e)

    try:
        return QtWebEnginePreviewWidget(parent), "webengine"
    except Exception as e:
        logger.debug("QtWebEngine предпросмотр недоступен, используем fallback: %s", e)

    return FallbackTextPreviewWidget(parent), "fallback"
