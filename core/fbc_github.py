import hmac
import json
import os
import re
import stat
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile

from core.fbc_local import (
    FBC_TARGET_VERSION,
    KNOWN_FBC_HASHES,
    FbcDownloadCancelledError,
    _matches_verified_cache,
    _save_verified_cache,
    compute_file_hashes,
    get_fbc_binary_name,
    inspect_fbc_binary,
    normalize_platform_arch,
)
from core.fs_utils import atomic_replace
from core.logger import get_logger
from core.updater import (
    DEFAULT_ALLOWED_UPDATE_HOSTS,
    _build_ssl_context,
    is_allowed_update_host,
    is_safe_http_url,
    safe_urlopen,
)
from core.version import __version__ as _APP_VERSION

logger = get_logger("fbc_manager")

MAX_HTTP_META_BYTES = 2 * 1024 * 1024
MAX_ARCHIVE_BIN_BYTES = 256 * 1024 * 1024
FBC_HTTP_USER_AGENT = f"FBC-GUI/{_APP_VERSION}"

FBC_GITHUB_REPO = "rupor-github/fb2cng"
FBC_RELEASES_API = f"https://api.github.com/repos/{FBC_GITHUB_REPO}/releases"


def _http_get_bytes(
    url,
    timeout=10,
    headers=None,
    max_bytes=MAX_HTTP_META_BYTES,
    allowed_hosts=None,
    allow_untrusted_hosts=False,
):
    if not is_safe_http_url(url, allow_relative=False, require_https=True):
        raise ValueError(f"Unsupported URL scheme: {url}")
    req_headers = {
        "User-Agent": FBC_HTTP_USER_AGENT,
        "Accept": "application/vnd.github+json",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    ctx = _build_ssl_context()
    if allow_untrusted_hosts:
        eff_hosts = allowed_hosts
    else:
        eff_hosts = DEFAULT_ALLOWED_UPDATE_HOSTS if allowed_hosts is None else allowed_hosts
    if eff_hosts is not None and not is_allowed_update_host(url, eff_hosts):
        raise ValueError(f"Untrusted URL host: {url}")
    with safe_urlopen(req, timeout=timeout, context=ctx, require_https=True, allowed_hosts=eff_hosts) as resp:
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"Response from {url} exceeds size limit ({max_bytes} bytes)")
    return data


def parse_checksums_text(text):
    """Разбирает текстовые файлы контрольных сумм (checksums.txt, *.md5, *.sha256, BSD MD5)."""
    parsed = {}
    if not text:
        return parsed
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Формат BSD: MD5 (filename) = <hex> или SHA256 (filename) = <hex>
        m_bsd = re.match(r"^(MD5|SHA256)\s*\(([^)]+)\)\s*=\s*([0-9a-fA-F]{32}|[0-9a-fA-F]{64})$", line, re.IGNORECASE)
        if m_bsd:
            algo = m_bsd.group(1).lower()
            fname = os.path.basename(m_bsd.group(2).strip()).lower()
            digest = m_bsd.group(3).lower()
            parsed.setdefault(fname, {})[algo] = digest
            continue
        # Формат GNU: <hex>  [*]<filename>
        m_gnu = re.match(r"^([0-9a-fA-F]{32}|[0-9a-fA-F]{64})\s+\*?(.+)$", line)
        if m_gnu:
            digest = m_gnu.group(1).lower()
            fname = os.path.basename(m_gnu.group(2).strip()).lower()
            algo = "md5" if len(digest) == 32 else "sha256"
            parsed.setdefault(fname, {})[algo] = digest
    return parsed


def fetch_github_release(version=FBC_TARGET_VERSION, timeout=10, *, allowed_hosts=None):
    """Загружает метаданные релиза fb2cng из GitHub Releases API."""
    if not version or str(version).lower() == "latest":
        url = f"{FBC_RELEASES_API}/latest"
    else:
        tag = str(version).strip()
        if not tag.startswith("v"):
            tag = f"v{tag}"
        url = f"{FBC_RELEASES_API}/tags/{tag}"
    raw = _http_get_bytes(url, timeout=timeout, allowed_hosts=allowed_hosts)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid GitHub release payload")
    return data


def fetch_release_checksums(release_data, timeout=10, *, allowed_hosts=None):
    """Собирает контрольные суммы из поля digest GitHub API и файлов checksums/*.md5/*.sha256 в релизе."""
    eff_hosts = DEFAULT_ALLOWED_UPDATE_HOSTS if allowed_hosts is None else allowed_hosts
    checksums = {}
    assets = release_data.get("assets") or []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").strip()
        low_name = name.lower()
        # Нативный digest из GitHub Releases API (например "sha256:...")
        raw_digest = str(asset.get("digest") or "").strip()
        if ":" in raw_digest:
            algo, hex_val = raw_digest.split(":", 1)
            algo = algo.strip().lower()
            hex_val = hex_val.strip().lower()
            if algo in ("md5", "sha256") and re.fullmatch(r"[0-9a-f]{32}|[0-9a-f]{64}", hex_val):
                checksums.setdefault(low_name, {})[algo] = hex_val

        # Отдельные текстовые файлы контрольных сумм
        if any(tok in low_name for tok in ("checksum", "md5", "sha256", "sha256sums", "md5sums")):
            dl_url = asset.get("browser_download_url")
            if dl_url and int(asset.get("size") or 0) <= 512 * 1024:
                try:
                    txt = _http_get_bytes(
                        dl_url,
                        timeout=timeout,
                        allowed_hosts=eff_hosts,
                    ).decode("utf-8", errors="replace")
                    for fn, algos in parse_checksums_text(txt).items():
                        checksums.setdefault(fn, {}).update(algos)
                except Exception as e:
                    logger.warning("Не удалось загрузить файл контрольных сумм %s: %s", name, e)
    return checksums


def select_release_asset(release_data, os_name=None, arch=None, *, normalize_platform_fn=None):
    """Подбирает подходящий архив fb2cng из списка активов GitHub-релиза под текущую ОС и архитектуру."""
    if os_name is None or arch is None:
        norm_fn = normalize_platform_fn or normalize_platform_arch
        det_os, det_arch = norm_fn()
        os_name = os_name or det_os
        arch = arch or det_arch

    assets = [a for a in (release_data.get("assets") or []) if isinstance(a, dict)]
    archive_assets = [
        a for a in assets
        if str(a.get("name") or "").lower().endswith((".zip", ".tar.gz", ".tgz"))
    ]
    if not archive_assets:
        return None

    os_aliases = {
        "darwin": ("darwin", "macos", "osx"),
        "windows": ("windows", "win"),
        "linux": ("linux",),
    }.get(os_name, (os_name,))

    arch_priority = [arch]
    if os_name == "windows" and arch == "arm64":
        arch_priority.append("amd64")
    elif os_name == "darwin" and arch == "arm64":
        arch_priority.extend(["universal", "amd64"])

    arch_aliases = {
        "arm64": ("arm64", "aarch64"),
        "amd64": ("amd64", "x86_64", "x64"),
        "386": ("386", "x86", "i386"),
        "universal": ("universal", "all"),
    }

    os_token_set = set(os_aliases)
    for pref_arch in arch_priority:
        a_tokens = set(arch_aliases.get(pref_arch, (pref_arch,)))
        for asset in archive_assets:
            low = str(asset.get("name") or "").lower()
            if not low.startswith("fbc"):
                continue
            parts = set(re.split(r"[-_.]+", low))
            if (parts & os_token_set) and (parts & a_tokens):
                return asset

    return None


def verify_binary_against_github(
    info,
    user_data_dir=None,
    check_github=True,
    timeout=8,
    *,
    normalize_platform_fn=None,
    fetch_release_fn=None,
    fetch_checksums_fn=None,
):
    """Проверяет подлинность найденного fbc по эталонным MD5/SHA256, локальному кэшу и GitHub-релизу."""
    if not info.get("is_fb2cng"):
        return {"verified": False, "source": "", "reason": info.get("error") or "not_fb2cng"}
    if not info.get("compatible"):
        return {"verified": False, "source": "", "reason": "incompatible_version"}

    norm_fn = normalize_platform_fn or normalize_platform_arch
    fetch_rel = fetch_release_fn or fetch_github_release
    fetch_cs = fetch_checksums_fn or fetch_release_checksums

    version = info.get("version", "")
    md5_hex = info.get("md5", "").lower()
    sha256_hex = info.get("sha256", "").lower()
    os_name, arch = norm_fn()
    plat_key = f"{os_name}-{arch}"

    # 1. Проверка по встроенным эталонным MD5/SHA256
    known = KNOWN_FBC_HASHES.get((version, plat_key))
    if known:
        k_md5 = str(known.get("md5") or "").lower()
        k_sha = str(known.get("sha256") or "").lower()
        if hmac.compare_digest(k_md5, md5_hex) and (not k_sha or hmac.compare_digest(k_sha, sha256_hex)):
            return {"verified": True, "source": "known_md5", "reason": ""}
        return {"verified": False, "source": "known_md5", "reason": "hash_mismatch"}

    # 2. Проверка по локальному кэшу ранее проверенных загрузок с GitHub
    if _matches_verified_cache(user_data_dir, version, md5_hex, sha256_hex):
        return {"verified": True, "source": "verified_cache", "reason": ""}

    # 3. Онлайн-проверка против релиза rupor-github/fb2cng на GitHub
    if not check_github:
        return {"verified": False, "unverified": True, "source": "local_version_only", "reason": "unverified_offline"}

    try:
        release = fetch_rel(version=version, timeout=timeout)
    except urllib.error.HTTPError as e:
        code = e.code
        try:
            e.close()
        except Exception as close_err:
            logger.debug("Не удалось закрыть HTTP-ответ ошибки: %s", close_err)
        if code == 404:
            return {"verified": False, "unverified": False, "source": "github", "reason": "unknown_release"}
        logger.warning("GitHub API недоступен при проверке fbc v%s (HTTP %s); бинарник не подтверждён", version, code)
        return {"verified": False, "unverified": True, "source": "offline_version_only", "reason": "github_unavailable"}
    except Exception as e:
        logger.warning("Не удалось связаться с GitHub для проверки fbc v%s: %s; бинарник не подтверждён", version, e)
        return {"verified": False, "unverified": True, "source": "offline_version_only", "reason": "github_unavailable"}

    checksums = fetch_cs(release, timeout=timeout)
    bin_name = get_fbc_binary_name(os_name).lower()
    expected_bin = checksums.get(bin_name)
    if expected_bin:
        if expected_bin.get("md5") and not hmac.compare_digest(str(expected_bin["md5"]).lower(), md5_hex):
            return {"verified": False, "source": "github_md5", "reason": "hash_mismatch"}
        if expected_bin.get("sha256") and not hmac.compare_digest(str(expected_bin["sha256"]).lower(), sha256_hex):
            return {"verified": False, "source": "github_sha256", "reason": "hash_mismatch"}
        _save_verified_cache(
            user_data_dir,
            {"version": version, "md5": md5_hex, "sha256": sha256_hex, "tag": release.get("tag_name", "")},
        )
        return {"verified": True, "unverified": False, "source": "github_checksum", "reason": ""}

    # Релиз v{version} существует на GitHub, но публикует только архивы без отдельного хэша бинарника:
    # НЕ помечаем его как verified и НЕ кэшируем хэш.
    if select_release_asset(release, os_name=os_name, arch=arch) is not None:
        return {"verified": False, "unverified": True, "source": "github_release_unhashed", "reason": "no_binary_checksum"}

    return {"verified": False, "source": "github", "reason": "no_matching_asset"}


def _copy_stream_limited(src, dst, max_bytes=MAX_ARCHIVE_BIN_BYTES):
    total = 0
    while True:
        chunk = src.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise RuntimeError(f"Extracted binary exceeds size limit ({max_bytes} bytes)")
        dst.write(chunk)


def _extract_fbc_from_archive(archive_path, dest_bin_path, bin_name, *, max_bytes=MAX_ARCHIVE_BIN_BYTES):
    """Безопасно извлекает исполняемый файл fbc/fbc.exe из .zip или .tar.gz архива с лимитом размера."""
    low = archive_path.lower()
    target_lower = bin_name.lower()

    if low.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            match = None
            for info in zf.infolist():
                name = info.filename
                if info.is_dir() or name.endswith("/"):
                    continue
                if stat.S_ISLNK((info.external_attr >> 16) & 0o170000):
                    continue
                if os.path.basename(name.replace("\\", "/")).lower() == target_lower:
                    match = info
                    break
            if not match:
                raise RuntimeError(f"Binary {bin_name} not found inside archive")
            with zf.open(match, "r") as src, open(dest_bin_path, "wb") as dst:
                _copy_stream_limited(src, dst, max_bytes=max_bytes)
        return dest_bin_path

    if low.endswith((".tar.gz", ".tgz")):
        with tarfile.open(archive_path, "r:gz") as tf:
            match = None
            for member in tf.getmembers():
                if member.isfile() and os.path.basename(member.name.replace("\\", "/")).lower() == target_lower:
                    match = member
                    break
            if not match:
                raise RuntimeError(f"Binary {bin_name} not found inside archive")
            src = tf.extractfile(match)
            if src is None:
                raise RuntimeError(f"Failed to extract {bin_name} from archive")
            with src, open(dest_bin_path, "wb") as dst:
                _copy_stream_limited(src, dst, max_bytes=max_bytes)
        return dest_bin_path

    raise RuntimeError(f"Unsupported archive format: {os.path.basename(archive_path)}")


def download_and_install_fbc(
    user_data_dir,
    target_version=FBC_TARGET_VERSION,
    progress_callback=None,
    cancel_event=None,
    timeout=30,
    *,
    allowed_hosts=None,
    max_archive_bytes=None,
    normalize_platform_fn=None,
    fetch_release_fn=None,
    fetch_checksums_fn=None,
    inspect_binary_fn=None,
):
    """Скачивает нужную версию fb2cng с GitHub, проверяет хэши и устанавливает в user_data_dir."""
    if cancel_event is not None and cancel_event.is_set():
        raise FbcDownloadCancelledError("Download cancelled")

    eff_hosts = DEFAULT_ALLOWED_UPDATE_HOSTS if allowed_hosts is None else allowed_hosts
    eff_max_bytes = MAX_ARCHIVE_BIN_BYTES if max_archive_bytes is None else max_archive_bytes
    norm_fn = normalize_platform_fn or normalize_platform_arch
    fetch_rel = fetch_release_fn or fetch_github_release
    fetch_cs = fetch_checksums_fn or fetch_release_checksums
    inspect_fn = inspect_binary_fn or inspect_fbc_binary

    os_name, arch = norm_fn()
    bin_name = get_fbc_binary_name(os_name)

    if progress_callback:
        progress_callback(0, 0, f"Fetching GitHub release v{target_version}...")

    try:
        release = fetch_rel(version=target_version, timeout=15)
    except urllib.error.HTTPError as e:
        code = e.code
        try:
            e.close()
        except Exception as close_err:
            logger.debug("Не удалось закрыть HTTP-ответ %s: %s", code, close_err)
        if code == 404 and target_version != "latest":
            release = fetch_rel(version="latest", timeout=15)
        else:
            raise

    if cancel_event is not None and cancel_event.is_set():
        raise FbcDownloadCancelledError("Download cancelled")

    asset = select_release_asset(release, os_name=os_name, arch=arch)
    if not asset or not asset.get("browser_download_url"):
        raise RuntimeError(f"No compatible fb2cng asset found for {os_name}-{arch} in {release.get('tag_name')}")

    asset_name = os.path.basename(str(asset["name"]).replace("\\", "/")).strip()
    if not asset_name or asset_name in (".", ".."):
        raise RuntimeError(f"Invalid release asset name: {asset.get('name')}")
    dl_url = str(asset["browser_download_url"])
    if not is_safe_http_url(dl_url, allow_relative=False, require_https=True):
        raise RuntimeError(f"Unsupported download URL scheme: {dl_url}")
    expected_size = int(asset.get("size") or 0)
    checksums = fetch_cs(release, timeout=10)

    os.makedirs(user_data_dir, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fbc_dl_") as tmp_dir:
        archive_path = os.path.join(tmp_dir, asset_name)
        req = urllib.request.Request(dl_url, headers={"User-Agent": FBC_HTTP_USER_AGENT})
        ctx = _build_ssl_context()

        downloaded = 0
        with safe_urlopen(
            req,
            timeout=timeout,
            context=ctx,
            require_https=True,
            allowed_hosts=eff_hosts,
        ) as resp, open(archive_path, "wb") as out_fh:
            try:
                total = max(0, int(resp.headers.get("Content-Length") or expected_size or 0))
            except (TypeError, ValueError):
                total = max(0, expected_size)
            if total > eff_max_bytes:
                raise RuntimeError(f"Download exceeds size limit ({eff_max_bytes} bytes)")
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise FbcDownloadCancelledError("Download cancelled")
                chunk = resp.read(65536)
                if not chunk:
                    break
                downloaded += len(chunk)
                if downloaded > eff_max_bytes:
                    raise RuntimeError(f"Download exceeds size limit ({eff_max_bytes} bytes)")
                out_fh.write(chunk)
                if progress_callback:
                    progress_callback(downloaded, total, asset_name)

        # Проверка контрольной суммы скачанного архива (GitHub API digest / checksums)
        archive_hashes = compute_file_hashes(archive_path)
        expected_archive = checksums.get(asset_name.lower()) or {}
        archive_verified = False
        if expected_archive.get("sha256"):
            if expected_archive["sha256"] != archive_hashes["sha256"]:
                raise RuntimeError(
                    f"SHA256 mismatch for {asset_name}: expected {expected_archive['sha256']}, got {archive_hashes['sha256']}"
                )
            archive_verified = True
        if expected_archive.get("md5"):
            if expected_archive["md5"] != archive_hashes["md5"]:
                raise RuntimeError(
                    f"MD5 mismatch for {asset_name}: expected {expected_archive['md5']}, got {archive_hashes['md5']}"
                )
            archive_verified = True

        fd_tmp, extracted_tmp = tempfile.mkstemp(prefix=f".{bin_name}.", suffix=".tmp", dir=user_data_dir)
        os.close(fd_tmp)
        try:
            _extract_fbc_from_archive(archive_path, extracted_tmp, bin_name, max_bytes=eff_max_bytes)

            # Криптографическая проверка распакованного бинарника ДО его запуска (--version)
            extracted_hashes = compute_file_hashes(extracted_tmp)
            bin_verified = False
            expected_bin = checksums.get(bin_name.lower()) or {}
            if expected_bin.get("sha256"):
                if expected_bin["sha256"] != extracted_hashes["sha256"]:
                    raise RuntimeError("Downloaded fbc binary SHA256 mismatch")
                bin_verified = True
            if expected_bin.get("md5"):
                if expected_bin["md5"] != extracted_hashes["md5"]:
                    raise RuntimeError("Downloaded fbc binary MD5 mismatch")
                bin_verified = True

            rel_ver = str(release.get("tag_name") or target_version or "").strip().lstrip("vV")
            known_pre = KNOWN_FBC_HASHES.get((rel_ver, f"{os_name}-{arch}"))
            if known_pre:
                if known_pre.get("md5") and known_pre["md5"] != extracted_hashes["md5"]:
                    raise RuntimeError("Downloaded fbc binary MD5 mismatch")
                if known_pre.get("sha256") and known_pre["sha256"] != extracted_hashes["sha256"]:
                    raise RuntimeError("Downloaded fbc binary SHA256 mismatch")
                bin_verified = True

            if not (archive_verified or bin_verified):
                raise RuntimeError(f"Missing SHA256/MD5 checksum for {asset_name}; refusing to execute unverified binary")

            if os.name != "nt":
                os.chmod(extracted_tmp, 0o755)

            # Архив/бинарник уже криптографически проверен по SHA256/MD5 выше
            info = inspect_fn(extracted_tmp, user_data_dir=user_data_dir, require_trusted_hash=False)
            if not info.get("is_fb2cng") or not info.get("compatible"):
                raise RuntimeError(
                    f"Downloaded binary failed verification: {info.get('error') or info.get('version')}"
                )

            # Повторная сверка по фактически возвращённой версии бинарника
            known = KNOWN_FBC_HASHES.get((info["version"], f"{os_name}-{arch}"))
            if known:
                if known.get("md5") and known["md5"] != info["md5"]:
                    raise RuntimeError("Downloaded fbc binary MD5 mismatch")
                if known.get("sha256") and known["sha256"] != info["sha256"]:
                    raise RuntimeError("Downloaded fbc binary SHA256 mismatch")

            final_path = os.path.join(user_data_dir, bin_name)
            atomic_replace(extracted_tmp, final_path)
            if os.name != "nt":
                os.chmod(final_path, 0o755)
        except Exception:
            if os.path.exists(extracted_tmp):
                try:
                    os.remove(extracted_tmp)
                except OSError:
                    pass
            raise

    _save_verified_cache(
        user_data_dir,
        {
            "version": info["version"],
            "md5": info["md5"],
            "sha256": info["sha256"],
            "tag": release.get("tag_name", f"v{info['version']}"),
            "asset": asset_name,
        },
    )
    logger.info(
        "Установлен fb2cng v%s (%s, md5=%s) из GitHub (%s)",
        info["version"], final_path, info["md5"], asset_name,
    )
    return {
        "ok": True,
        "path": final_path,
        "version": info["version"],
        "md5": info["md5"],
        "sha256": info["sha256"],
        "source": "github_download",
        "downloaded": True,
        "reason": "",
        "error": "",
    }
