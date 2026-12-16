"""Фоновые QThread-воркеры Cover Studio и пакетное применение обложек к очереди книг."""

from __future__ import annotations

import io
import sys
import threading
from pathlib import Path

from PIL import Image
from PyQt6.QtCore import QThread, QTimer, pyqtSignal
from PyQt6.QtWidgets import QWidget

from core.ai.http import AiCancelledError
from core.cover_ai import build_cover_prompt, generate_cover_background
from core.cover_studio import (
    CoverMetadata,
    CoverSpec,
    render_cover_bytes,
    render_cover_preview_pair,
    render_template_thumbnail,
)
from core.i18n import LOCALE, tr
from core.logger import get_logger
from core.undo_commands import UpdateBooksCommand, snapshot_book_state

logger = get_logger("cover_studio_dialog")


def _resolve_render_cover_bytes():
    """Возвращает render_cover_bytes с учётом возможного monkeypatch на фасаде cover_studio."""
    facade = sys.modules.get("ui.dialogs.cover_studio")
    if facade is not None:
        fn = getattr(facade, "render_cover_bytes", None)
        if callable(fn):
            return fn
    return render_cover_bytes


class _CoverPreviewWorker(QThread):
    """Фоновый поток рендеринга превью обложки и симуляции E Ink."""

    rendered = pyqtSignal(int, bytes, bytes, object)

    def __init__(
        self,
        gen: int,
        meta: CoverMetadata,
        spec: CoverSpec,
        preview_eink_mode: str,
        *,
        fonts_dir: Path | str | None = None,
        ai_bg_image: Image.Image | None = None,
        ai_cache_path: Path | str | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._gen = gen
        self._meta = meta
        self._spec = spec
        self._preview_eink_mode = preview_eink_mode
        self._fonts_dir = fonts_dir
        self._ai_bg_image = ai_bg_image
        self._ai_cache_path = ai_cache_path

    def run(self) -> None:
        if self.isInterruptionRequested():
            return
        try:
            rendered_bytes, preview_bytes = render_cover_preview_pair(
                self._meta,
                self._spec,
                fonts_dir=self._fonts_dir,
                preview_eink_mode=self._preview_eink_mode,
                ai_bg_image=self._ai_bg_image,
                ai_cache_path=self._ai_cache_path,
            )
        except Exception as e:
            logger.debug("Ошибка фонового рендеринга превью Cover Studio: %s", e)
            return
        if not self.isInterruptionRequested():
            self.rendered.emit(self._gen, rendered_bytes, preview_bytes, self._spec)


class _CoverAiPromptWorker(QThread):
    """Фоновый поток формирования промпта обложки из аннотации/метаданных."""

    prompt_ready = pyqtSignal(str, str)

    def __init__(self, meta: CoverMetadata, app_settings: dict, style: str, parent=None):
        super().__init__(parent)
        self._meta = meta
        self._app_settings = dict(app_settings or {})
        self._style = style
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def run(self) -> None:
        try:
            prompt = build_cover_prompt(
                self._meta,
                app_settings=self._app_settings,
                style=self._style,
                use_llm=True,
                cancel_event=self._cancel_event,
            )
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.prompt_ready.emit(prompt, "")
        except AiCancelledError:
            pass
        except Exception as e:
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.prompt_ready.emit("", str(e))


class _CoverAiGenWorker(QThread):
    """Фоновый поток генерации AI-фона обложки с поддержкой прогресса, отмены и кэша."""

    progress = pyqtSignal(str, int, int)
    generated = pyqtSignal(bytes, str, bool, str)

    def __init__(
        self,
        prompt: str,
        app_settings: dict,
        *,
        seed: int,
        style: str,
        cache_path: Path | str | None,
        parent=None,
    ):
        super().__init__(parent)
        self._prompt = prompt
        self._app_settings = dict(app_settings or {})
        self._seed = seed
        self._style = style
        self._cache_path = cache_path
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def _on_progress(self, stage: str, current: int, total: int) -> None:
        if not self._cancel_event.is_set() and not self.isInterruptionRequested():
            self.progress.emit(str(stage), int(current), int(total))

    def run(self) -> None:
        try:
            png_bytes, cache_key = generate_cover_background(
                self._prompt,
                self._app_settings,
                seed=self._seed,
                style=self._style,
                cache_path=self._cache_path,
                cancel_event=self._cancel_event,
                on_progress=self._on_progress,
            )
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.generated.emit(png_bytes, cache_key, False, "")
        except AiCancelledError:
            self.generated.emit(b"", "", True, "")
        except Exception as e:
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.generated.emit(b"", "", False, str(e))


class _TemplateThumbnailsWorker(QThread):
    """Фоновый поток генерации миниатюр шаблонов Cover Studio."""

    thumbnail_ready = pyqtSignal(str, bytes)

    def __init__(
        self,
        template_ids: list[str],
        palette_id: str,
        *,
        fonts_dir: Path | str | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._template_ids = list(template_ids)
        self._palette_id = palette_id
        self._fonts_dir = fonts_dir

    def run(self) -> None:
        for tpl_id in self._template_ids:
            if self.isInterruptionRequested():
                return
            try:
                thumb = render_template_thumbnail(
                    tpl_id,
                    palette_id=self._palette_id,
                    size=(128, 192),
                    fonts_dir=self._fonts_dir,
                )
                buf = io.BytesIO()
                thumb.save(buf, format="PNG")
                if not self.isInterruptionRequested():
                    self.thumbnail_ready.emit(tpl_id, buf.getvalue())
            except Exception as e:
                logger.debug("Ошибка рендеринга миниатюры %s в Cover Studio: %s", tpl_id, e)


class CoverStudioBatchWorker(QThread):
    """Фоновый поток пакетной генерации обложек Cover Studio с прогрессом и отменой."""

    progress = pyqtSignal(int, int, str)
    finished_batch = pyqtSignal(list, bool, object)

    def __init__(
        self,
        tasks,
        spec: CoverSpec,
        *,
        fonts_dir: Path | str | None = None,
        ai_cache_path: Path | str | None = None,
        single_book: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._tasks = list(tasks or [])
        self._spec = spec
        self._fonts_dir = fonts_dir
        self._ai_cache_path = ai_cache_path
        self._single_book = bool(single_book)
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set() or self.isInterruptionRequested()

    def run(self) -> None:
        mime = "image/png" if self._spec.output_format.upper() == "PNG" else "image/jpeg"
        eff_spec = (
            self._spec
            if self._single_book
            else CoverSpec(**{**self._spec.__dict__, "custom_subtitle": ""})
        )
        changes = []
        total = len(self._tasks)
        try:
            for idx, (item_id, label, meta, before) in enumerate(self._tasks, start=1):
                if self.is_cancelled():
                    self.finished_batch.emit([], True, None)
                    return
                self.progress.emit(idx, total, label)
                render_fn = _resolve_render_cover_bytes()
                cover_bytes = render_fn(
                    meta,
                    eff_spec,
                    fonts_dir=self._fonts_dir,
                    ai_cache_path=self._ai_cache_path,
                )
                if self.is_cancelled():
                    self.finished_batch.emit([], True, None)
                    return
                after = {
                    **before,
                    "cover_bytes": cover_bytes,
                    "cover_mime": mime,
                    "cover_modified": True,
                }
                if before != after:
                    changes.append({"item_id": item_id, "before": before, "after": after})
            self.finished_batch.emit(changes, False, None)
        except Exception as e:
            self.finished_batch.emit([], self.is_cancelled(), e)


def _prepare_cover_studio_tasks(target, item_ids, *, only_missing: bool, lang: str):
    tasks = []
    for item_id in item_ids:
        data = target.files_data.get(item_id)
        if not data:
            continue
        if only_missing and data.get("cover_bytes"):
            continue
        meta = CoverMetadata.from_book_data(data, lang=lang)
        before = snapshot_book_state(data)
        label = data.get("display_name") or meta.title or str(item_id)
        tasks.append((item_id, label, meta, before))
    return tasks


def apply_cover_studio_to_books(
    target,
    item_ids,
    spec: CoverSpec,
    *,
    only_missing: bool = False,
    fonts_dir: Path | str | None = None,
    ai_cache_path: Path | str | None = None,
    undo_text: str | None = None,
    background: bool = False,
    on_finished=None,
):
    """Генерирует обложки для списка ``item_ids`` и применяет их одной командой ``UpdateBooksCommand``.

    При ``background=True`` запускает ``CoverStudioBatchWorker`` в фоновом потоке с индикацией прогресса
    и возможностью отмены, возвращая экземпляр воркера (или ``None``, если задач нет).
    При ``background=False`` выполняет синхронно и возвращает количество обновлённых книг.
    """
    lang = LOCALE.lang_code or "ru"
    tasks = _prepare_cover_studio_tasks(target, item_ids, only_missing=only_missing, lang=lang)

    if not background:
        mime = "image/png" if spec.output_format.upper() == "PNG" else "image/jpeg"
        eff_spec = spec if len(item_ids) == 1 else CoverSpec(**{**spec.__dict__, "custom_subtitle": ""})
        changes = []
        render_fn = _resolve_render_cover_bytes()
        for item_id, _label, meta, before in tasks:
            cover_bytes = render_fn(
                meta,
                eff_spec,
                fonts_dir=fonts_dir,
                ai_cache_path=ai_cache_path,
            )
            after = {
                **before,
                "cover_bytes": cover_bytes,
                "cover_mime": mime,
                "cover_modified": True,
            }
            if before != after:
                changes.append({"item_id": item_id, "before": before, "after": after})
        if changes:
            label = undo_text or tr("converter.undo_cover_studio", count=len(changes))
            target.undo_stack.push(UpdateBooksCommand(target, changes, label))
        if on_finished is not None:
            on_finished(len(changes), False)
        return len(changes)

    if not tasks:
        if on_finished is not None:
            on_finished(0, False)
        return None

    from ui.dialogs.common import show_themed_message
    from ui.dialogs.progress import ImportProgressDialog

    existing = getattr(target, "_bg_task_worker", None)
    if existing is not None:
        try:
            if existing.isRunning():
                if isinstance(target, QWidget):
                    show_themed_message(target, tr("common.warning"), tr("common.busy_workers_warning"), "warning")
                return None
        except RuntimeError:
            pass

    parent_w = target if isinstance(target, QWidget) else None
    worker = CoverStudioBatchWorker(
        tasks,
        spec,
        fonts_dir=fonts_dir,
        ai_cache_path=ai_cache_path,
        single_book=(len(item_ids) == 1),
        parent=parent_w,
    )
    target._bg_task_worker = worker

    prog_dlg = None
    dlg_timer = None
    if parent_w is not None:
        prog_dlg = ImportProgressDialog(
            parent_w,
            title=tr("converter.cover_studio_progress_title"),
            initial_status=tr("converter.cover_studio_progress_running"),
            cancelling_text=tr("converter.progress_stopping"),
            progress_key="converter.progress_item",
            icon="palette",
        )
        target._bg_progress_dlg = prog_dlg
        worker.progress.connect(prog_dlg.update_progress)
        prog_dlg.cancel_requested.connect(worker.cancel)
        dlg_timer = QTimer(parent_w)
        dlg_timer.setSingleShot(True)
        target._bg_progress_timer = dlg_timer

        def _show_dlg(w=worker, d=prog_dlg):
            try:
                if w.isRunning() and not d.isVisible():
                    d.open()
            except RuntimeError:
                pass

        dlg_timer.timeout.connect(_show_dlg)
        dlg_timer.start(180)

    def _on_done(changes, cancelled, error, w=worker, d=prog_dlg, tm=dlg_timer):
        if getattr(target, "_bg_task_worker", None) is w:
            target._bg_task_worker = None
        if tm is not None:
            try:
                if tm.isActive():
                    tm.stop()
            except RuntimeError:
                pass
        if d is not None:
            if getattr(target, "_bg_progress_dlg", None) is d:
                target._bg_progress_dlg = None
            try:
                d.finish_and_close()
                d.deleteLater()
            except RuntimeError:
                pass
        if getattr(target, "_closing", False):
            return
        if error is not None:
            if parent_w is not None:
                show_themed_message(parent_w, tr("common.error"), tr("converter.err_update_cover", e=error), "error")
            if on_finished is not None:
                on_finished(0, False)
            return
        applied = 0
        if not cancelled and changes:
            live_changes = [ch for ch in changes if ch["item_id"] in target.files_data]
            if live_changes:
                label = undo_text or tr("converter.undo_cover_studio", count=len(live_changes))
                target.undo_stack.push(UpdateBooksCommand(target, live_changes, label))
                applied = len(live_changes)
        if on_finished is not None:
            on_finished(applied, bool(cancelled))

    worker.finished_batch.connect(_on_done)
    worker.finished.connect(worker.deleteLater)
    worker.start()
    return worker
