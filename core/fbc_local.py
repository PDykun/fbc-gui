import hashlib
import hmac
import json
import os
import platform
import re
import shutil
import subprocess
import sys

from core.config import atomic_write_text
from core.logger import get_logger
from core.updater import parse_version_tuple

logger = get_logger("fbc_manager")

FBC_MIN_VERSION = "2.1.1"
FBC_MAX_MAJOR = 2
FBC_TARGET_VERSION = "2.1.1"
FBC_VERIFIED_CACHE_FILE = "fbc_verified.json"

# Эталонные контрольные суммы официальных бинарников fb2cng (для мгновенной оффлайн-проверки)
KNOWN_FBC_HASHES = {
    ("2.1.1", "darwin-arm64"): {
        "md5": "7b59c71d33402c3103bf8166c72a7f4a",
        "sha256": "500c73124cc63a827bf0fb908a9a53d3f2bbf72f3000c1ca87c656705eb9187e",
    },
    ("2.1.1", "windows-amd64"): {
        "md5": "af2efed9af0ac5b121613e5b4c03a2ac",
        "sha256": "c3b55c4a477c47208330913d6f0a9ec80ebc9d43563b5de3c134f2059cb4bef8",
    },
}

_FBC_VERSION_RE = re.compile(
    r"fbc\s+version\s+v?(\d+(?:\.\d+)+)\s*\((go[^)]*)\)(?:\s*:\s*([0-9a-fA-F]{7,40}))?",
    re.IGNORECASE,
)


class FbcDownloadCancelledError(Exception):
    """Исключение, выбрасываемое при отмене загрузки fb2cng пользователем."""


def get_fbc_binary_name(os_name=None):
    target_os = (os_name or ("windows" if os.name == "nt" else sys.platform)).lower()
    return "fbc.exe" if target_os.startswith("win") else "fbc"


def normalize_platform_arch(sys_platform=None, machine=None):
    """Возвращает нормализованную пару (os_name, arch), например ('darwin', 'arm64') или ('windows', 'amd64')."""
    plat = (sys_platform or sys.platform).lower()
    if plat.startswith("darwin") or plat.startswith("mac"):
        os_name = "darwin"
    elif plat.startswith("win") or plat in ("nt", "cygwin", "msys"):
        os_name = "windows"
    else:
        os_name = "linux"

    raw_arch = (machine or platform.machine() or "").lower().strip()
    if raw_arch in ("arm64", "aarch64"):
        arch = "arm64"
    elif raw_arch in ("x86_64", "amd64", "x64"):
        arch = "amd64"
    elif raw_arch in ("i386", "i686", "x86", "386"):
        arch = "386"
    else:
        arch = raw_arch or "amd64"
    return os_name, arch


def compute_file_hashes(filepath):
    """Вычисляет MD5 и SHA256 файла."""
    h_md5 = hashlib.md5()
    h_sha256 = hashlib.sha256()
    with open(filepath, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h_md5.update(chunk)
            h_sha256.update(chunk)
    return {
        "md5": h_md5.hexdigest().lower(),
        "sha256": h_sha256.hexdigest().lower(),
    }


def parse_fbc_version_output(output_text):
    """Разбирает вывод `fbc --version` и проверяет, что это именно fb2cng."""
    if not output_text:
        return None
    m = _FBC_VERSION_RE.search(output_text)
    if not m:
        return None
    return {
        "version": m.group(1).strip(),
        "go_version": m.group(2).strip(),
        "commit": (m.group(3) or "").strip(),
        "raw": output_text.strip(),
    }


def is_compatible_fbc_version(ver_str, min_version=FBC_MIN_VERSION, max_major=FBC_MAX_MAJOR):
    """Проверяет, что версия fb2cng не ниже минимальной и принадлежит совместимой мажорной ветке."""
    if not ver_str:
        return False
    cur = parse_version_tuple(ver_str)
    req = parse_version_tuple(min_version)
    max_len = max(len(cur), len(req))
    cur_pad = cur + (0,) * (max_len - len(cur))
    req_pad = req + (0,) * (max_len - len(req))
    if cur_pad < req_pad:
        return False
    if max_major is not None and cur_pad[0] > int(max_major):
        return False
    return True


def find_local_fbc_candidates(user_data_dir=None, extra_dirs=None, include_system_path=True):
    """Ищет исполняемый файл fbc/fbc.exe по путям ОС (PATH, стандартные каталоги) и в папке данных приложения."""
    bin_name = get_fbc_binary_name()
    raw_candidates = []

    if include_system_path:
        which_hit = shutil.which(bin_name)
        if which_hit:
            raw_candidates.append(which_hit)

        env_path = os.environ.get("PATH", "")
        for p_dir in env_path.split(os.pathsep):
            p_dir = p_dir.strip().strip('"')
            if p_dir:
                raw_candidates.append(os.path.join(p_dir, bin_name))

        # Стандартные пути ОС (на macOS GUI-приложения из Finder часто не получают /opt/homebrew/bin в PATH)
        if sys.platform == "darwin":
            std_dirs = [
                "/opt/homebrew/bin",
                "/usr/local/bin",
                os.path.expanduser("~/.local/bin"),
                os.path.expanduser("~/bin"),
            ]
        elif os.name == "nt":
            std_dirs = [
                os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "fb2cng"),
                os.path.join(os.environ.get("ProgramFiles", ""), "fb2cng"),
                os.path.join(os.environ.get("ProgramFiles(x86)", ""), "fb2cng"),
            ]
        else:
            std_dirs = [
                "/usr/local/bin",
                "/usr/bin",
                os.path.expanduser("~/.local/bin"),
                os.path.expanduser("~/bin"),
            ]
        for s_dir in std_dirs:
            if s_dir:
                raw_candidates.append(os.path.join(s_dir, bin_name))

    if user_data_dir:
        raw_candidates.append(os.path.join(user_data_dir, bin_name))

    for e_dir in (extra_dirs or ()):
        if e_dir:
            raw_candidates.append(os.path.join(e_dir, bin_name))

    found = []
    seen = set()
    for cand in raw_candidates:
        if not cand or not os.path.isfile(cand):
            continue
        try:
            real = os.path.realpath(cand)
        except OSError:
            real = os.path.abspath(cand)
        if real in seen:
            continue
        seen.add(real)
        found.append(cand)
    return found


def _load_verified_cache(user_data_dir):
    if not user_data_dir:
        return {}
    cache_path = os.path.join(user_data_dir, FBC_VERIFIED_CACHE_FILE)
    if not os.path.isfile(cache_path):
        return {}
    try:
        with open(cache_path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_verified_cache(user_data_dir, entry):
    if not user_data_dir:
        return
    cache_path = os.path.join(user_data_dir, FBC_VERIFIED_CACHE_FILE)
    try:
        os.makedirs(user_data_dir, exist_ok=True)
        cache = _load_verified_cache(user_data_dir)
        entries = cache.get("verified")
        if not isinstance(entries, list):
            entries = []
        # Обновляем или добавляем запись по MD5
        entries = [e for e in entries if isinstance(e, dict) and e.get("md5") != entry.get("md5")]
        entries.insert(0, entry)
        cache["verified"] = entries[:16]
        atomic_write_text(cache_path, json.dumps(cache, ensure_ascii=False, indent=2))
    except Exception as e:
        logger.warning("Не удалось сохранить кэш проверки fbc: %s", e)


def _matches_verified_cache(user_data_dir, version, md5_hex, sha256_hex):
    cache = _load_verified_cache(user_data_dir)
    md5_low = str(md5_hex or "").lower()
    sha_low = str(sha256_hex or "").lower()
    for item in cache.get("verified") or []:
        if not isinstance(item, dict):
            continue
        item_md5 = str(item.get("md5") or "").lower()
        item_sha = str(item.get("sha256") or "").lower()
        if (
            item.get("version") == version
            and hmac.compare_digest(item_md5, md5_low)
            and (not sha_low or hmac.compare_digest(item_sha, sha_low))
        ):
            return True
    return False


def _match_trusted_binary_hash(md5_hex, sha256_hex, user_data_dir=None, *, normalize_platform_fn=None):
    """Проверяет SHA-256 (и MD5) бинарника по KNOWN_FBC_HASHES и локальному кэшу fbc_verified.json до запуска."""
    sha_low = str(sha256_hex or "").strip().lower()
    md5_low = str(md5_hex or "").strip().lower()
    if not sha_low:
        return None

    norm_fn = normalize_platform_fn or normalize_platform_arch
    os_name, arch = norm_fn()
    plat_key = f"{os_name}-{arch}"
    for (ver, pkey), known in KNOWN_FBC_HASHES.items():
        if pkey != plat_key:
            continue
        k_sha = str(known.get("sha256") or "").strip().lower()
        k_md5 = str(known.get("md5") or "").strip().lower()
        if k_sha and hmac.compare_digest(k_sha, sha_low) and (not k_md5 or not md5_low or hmac.compare_digest(k_md5, md5_low)):
            return {"version": ver, "source": "known_md5"}

    cache = _load_verified_cache(user_data_dir)
    for item in cache.get("verified") or []:
        if not isinstance(item, dict):
            continue
        c_sha = str(item.get("sha256") or "").strip().lower()
        c_md5 = str(item.get("md5") or "").strip().lower()
        if c_sha and hmac.compare_digest(c_sha, sha_low) and (not c_md5 or not md5_low or hmac.compare_digest(c_md5, md5_low)):
            return {"version": str(item.get("version") or ""), "source": "verified_cache"}

    return None


def inspect_fbc_binary(
    filepath,
    timeout=5,
    *,
    user_data_dir=None,
    require_trusted_hash=True,
    normalize_platform_fn=None,
):
    """Идентифицирует локальный файл fbc: проверяет SHA-256 по доверенным хэшам ДО запуска `--version`."""
    result = {
        "path": filepath,
        "exists": False,
        "is_fb2cng": False,
        "version": "",
        "go_version": "",
        "commit": "",
        "compatible": False,
        "md5": "",
        "sha256": "",
        "hash_trusted": False,
        "trust_source": "",
        "error": "",
    }
    if not filepath or not os.path.isfile(filepath):
        result["error"] = "file_not_found"
        return result

    result["exists"] = True
    try:
        hashes = compute_file_hashes(filepath)
        result["md5"] = hashes["md5"]
        result["sha256"] = hashes["sha256"]
    except Exception as e:
        result["error"] = f"hash_error: {e}"
        return result

    trusted = _match_trusted_binary_hash(
        result["md5"],
        result["sha256"],
        user_data_dir=user_data_dir,
        normalize_platform_fn=normalize_platform_fn,
    )
    if trusted is not None:
        result["hash_trusted"] = True
        result["trust_source"] = trusted["source"]
    elif require_trusted_hash:
        result["error"] = "unverified_binary_hash"
        return result

    if os.name != "nt" and not os.access(filepath, os.X_OK):
        try:
            os.chmod(filepath, 0o755)
        except OSError:
            pass

    run_kwargs = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "stdin": subprocess.DEVNULL,
        "text": True,
        "timeout": timeout,
    }
    if os.name == "nt":
        run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    try:
        proc = subprocess.run([filepath, "--version"], **run_kwargs)
        combined = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()
        parsed = parse_fbc_version_output(combined)
        if not parsed:
            result["error"] = "not_fb2cng"
            return result
        result["is_fb2cng"] = True
        result["version"] = parsed["version"]
        result["go_version"] = parsed["go_version"]
        result["commit"] = parsed["commit"]
        result["compatible"] = is_compatible_fbc_version(parsed["version"])
        if not result["compatible"]:
            result["error"] = "incompatible_version"
        return result
    except subprocess.TimeoutExpired:
        result["error"] = "version_timeout"
        return result
    except Exception as e:
        result["error"] = f"exec_error: {e}"
        return result
