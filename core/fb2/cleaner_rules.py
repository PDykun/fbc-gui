import json
import os
import re
import sys
from dataclasses import dataclass

from core.fb2.common import logger

RULES_SCHEMA_VERSION = 1
MAX_RULES_FILE_BYTES = 2 * 1024 * 1024
MAX_REGEX_PATTERN_LEN = 512

VALID_SCOPES = frozenset({"section", "chapter_tail", "paragraph", "annotation"})
VALID_POSITIONS = frozenset({"head", "tail", "any"})
VALID_CONFIDENCES = frozenset({"high", "medium"})

# Базовая эвристическая защита от катастрофического backtracking (ReDoS) в пользовательских regex
_BACKREFERENCE_RE = re.compile(r"(?<!\\)\\[1-9]")
_NESTED_QUANTIFIER_RE = re.compile(
    r"\((?:[^()\\]|\\.)*(?:[*+]|\{\s*\d+\s*,)(?:[^()\\]|\\.)*\)\s*(?:[*+]|\{\s*\d+\s*,)"
)


@dataclass(frozen=True)
class CleanerRule:
    """Скомпилированное правило поиска спама/рекламы в FB2."""

    id: str
    name_ru: str
    name_en: str
    category: str
    scope: str
    position: str
    max_chars: int
    max_paragraphs: int
    confidence: str
    enabled: bool
    pattern: str
    compiled: re.Pattern
    start_pattern: str = ""
    start_compiled: re.Pattern | None = None
    is_builtin: bool = True

    def localized_name(self, lang="ru"):
        code = str(lang or "ru").strip().lower()
        if code.startswith("ru"):
            return self.name_ru or self.name_en or self.id
        return self.name_en or self.name_ru or self.id


def is_safe_regex_pattern(pattern):
    """Проверяет регулярное выражение на базовую безопасность (длина, ReDoS-паттерны, валидность)."""
    if not isinstance(pattern, str):
        return False, "Pattern must be a string"
    raw = pattern.strip()
    if not raw:
        return False, "Pattern is empty"
    if len(raw) > MAX_REGEX_PATTERN_LEN:
        return False, f"Pattern exceeds {MAX_REGEX_PATTERN_LEN} characters"
    if _BACKREFERENCE_RE.search(raw):
        return False, "Backreferences are not allowed in cleaner rules"
    if _NESTED_QUANTIFIER_RE.search(raw):
        return False, "Nested quantifiers are not allowed (ReDoS protection)"
    try:
        re.compile(raw)
    except re.error as e:
        return False, f"Invalid regex: {e}"
    return True, ""


def _parse_rule_entry(entry, *, is_builtin=True):
    if not isinstance(entry, dict):
        return None
    rule_id = str(entry.get("id") or "").strip()
    if not rule_id or len(rule_id) > 120:
        return None
    scope = str(entry.get("scope") or "paragraph").strip().lower()
    if scope not in VALID_SCOPES:
        return None
    position = str(entry.get("position") or "any").strip().lower()
    if position not in VALID_POSITIONS:
        position = "any"
    confidence = str(entry.get("confidence") or "medium").strip().lower()
    if confidence not in VALID_CONFIDENCES:
        confidence = "medium"
    pattern = str(entry.get("pattern") or "").strip()
    ok, reason = is_safe_regex_pattern(pattern)
    if not ok:
        logger.warning("Пропущено правило чистильщика %r: %s", rule_id, reason)
        return None
    try:
        compiled = re.compile(pattern)
    except re.error as e:
        logger.warning("Не удалось скомпилировать правило %r: %s", rule_id, e)
        return None

    start_pattern = str(entry.get("start_pattern") or "").strip()
    start_compiled = None
    if start_pattern:
        ok_s, reason_s = is_safe_regex_pattern(start_pattern)
        if not ok_s:
            logger.warning("Пропущено правило чистильщика %r (start_pattern): %s", rule_id, reason_s)
            return None
        try:
            start_compiled = re.compile(start_pattern)
        except re.error as e:
            logger.warning("Не удалось скомпилировать start_pattern правила %r: %s", rule_id, e)
            return None

    default_max_chars = 3000 if scope in ("section", "chapter_tail") else 600
    try:
        max_chars = max(40, min(20000, int(entry.get("max_chars", default_max_chars))))
    except (TypeError, ValueError):
        max_chars = default_max_chars

    default_max_paras = 30 if scope == "section" else (16 if scope == "chapter_tail" else 1)
    try:
        max_paragraphs = max(1, min(200, int(entry.get("max_paragraphs", default_max_paras))))
    except (TypeError, ValueError):
        max_paragraphs = default_max_paras

    name_ru = str(entry.get("name_ru") or entry.get("name") or rule_id).strip()
    name_en = str(entry.get("name_en") or entry.get("name") or name_ru or rule_id).strip()
    category = str(entry.get("category") or "site_watermark").strip().lower() or "site_watermark"
    enabled = bool(entry.get("enabled", True))

    return CleanerRule(
        id=rule_id,
        name_ru=name_ru,
        name_en=name_en,
        category=category,
        scope=scope,
        position=position,
        max_chars=max_chars,
        max_paragraphs=max_paragraphs,
        confidence=confidence,
        enabled=enabled,
        pattern=pattern,
        compiled=compiled,
        start_pattern=start_pattern,
        start_compiled=start_compiled,
        is_builtin=is_builtin,
    )


def _load_rules_json_file(filepath):
    if not filepath or not os.path.isfile(filepath):
        return []
    if os.path.getsize(filepath) > MAX_RULES_FILE_BYTES:
        logger.warning("Файл правил чистильщика превышает лимит размера: %s", filepath)
        return []
    try:
        with open(filepath, encoding="utf-8-sig") as fh:
            payload = json.load(fh)
    except Exception as e:
        logger.warning("Не удалось прочитать файл правил чистильщика %s: %s", filepath, e)
        return []
    if isinstance(payload, dict):
        rules = payload.get("rules")
        return rules if isinstance(rules, list) else []
    if isinstance(payload, list):
        return payload
    return []


def get_bundled_cleaner_rules_dir():
    """Возвращает путь к встроенному каталогу cleaner_rules_defaults."""
    if getattr(sys, "frozen", False):
        bundle_dir = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
        cand = os.path.join(bundle_dir, "cleaner_rules_defaults")
        if os.path.isdir(cand):
            return cand
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(repo_root, "cleaner_rules_defaults")


def sync_bundled_cleaner_rules(bundled_dir, target_dir):
    """Копирует встроенный builtin_rules.json в пользовательскую папку, не затрагивая user_rules.json."""
    if not bundled_dir or not target_dir or not os.path.isdir(bundled_dir):
        return None
    src_fp = os.path.join(bundled_dir, "builtin_rules.json")
    if not os.path.isfile(src_fp):
        return None
    os.makedirs(target_dir, exist_ok=True)
    dst_fp = os.path.join(target_dir, "builtin_rules.json")
    try:
        with open(src_fp, encoding="utf-8") as sf:
            src_text = sf.read()
        if os.path.isfile(dst_fp):
            with open(dst_fp, encoding="utf-8") as df:
                if df.read() == src_text:
                    return dst_fp
        from core.config import atomic_write_text

        atomic_write_text(dst_fp, src_text)
        return dst_fp
    except Exception as e:
        logger.warning("Не удалось синхронизировать встроенные правила чистильщика: %s", e)
        return None


def load_cleaner_rules(bundled_path=None, user_rules_path=None):
    """Загружает встроенные правила чистильщика и объединяет их с пользовательскими переопределениями."""
    if not bundled_path:
        bundled_path = os.path.join(get_bundled_cleaner_rules_dir(), "builtin_rules.json")

    raw_builtin = _load_rules_json_file(bundled_path)
    rules_by_id = {}
    ordered_ids = []

    for item in raw_builtin:
        parsed = _parse_rule_entry(item, is_builtin=True)
        if parsed is None:
            continue
        if parsed.id not in rules_by_id:
            ordered_ids.append(parsed.id)
        rules_by_id[parsed.id] = parsed

    if user_rules_path and os.path.isfile(user_rules_path):
        raw_user = _load_rules_json_file(user_rules_path)
        for item in raw_user:
            if not isinstance(item, dict):
                continue
            rid = str(item.get("id") or "").strip()
            if not rid:
                continue
            if rid in rules_by_id and "pattern" not in item:
                # Пользовательское переопределение вкл/выкл или confidence для встроенного правила
                base = rules_by_id[rid]
                new_enabled = bool(item.get("enabled", base.enabled))
                new_conf = str(item.get("confidence") or base.confidence).strip().lower()
                if new_conf not in VALID_CONFIDENCES:
                    new_conf = base.confidence
                rules_by_id[rid] = CleanerRule(
                    id=base.id,
                    name_ru=base.name_ru,
                    name_en=base.name_en,
                    category=base.category,
                    scope=base.scope,
                    position=base.position,
                    max_chars=base.max_chars,
                    max_paragraphs=base.max_paragraphs,
                    confidence=new_conf,
                    enabled=new_enabled,
                    pattern=base.pattern,
                    compiled=base.compiled,
                    start_pattern=base.start_pattern,
                    start_compiled=base.start_compiled,
                    is_builtin=True,
                )
            else:
                parsed = _parse_rule_entry(item, is_builtin=False)
                if parsed is None:
                    continue
                if parsed.id not in rules_by_id:
                    ordered_ids.append(parsed.id)
                rules_by_id[parsed.id] = parsed

    return [rules_by_id[rid] for rid in ordered_ids if rid in rules_by_id]


def load_raw_user_rules(user_rules_path):
    """Возвращает сырой список записей из user_rules.json (переопределения и пользовательские правила)."""
    if not user_rules_path or not os.path.isfile(user_rules_path):
        return []
    return [dict(item) for item in _load_rules_json_file(user_rules_path) if isinstance(item, dict)]


def _normalize_user_rule_entry(entry, *, builtin_ids=None):
    if not isinstance(entry, dict):
        raise ValueError("Rule entry must be a JSON object")
    rid = str(entry.get("id") or "").strip()
    if not rid or len(rid) > 120:
        raise ValueError("Rule id must be a non-empty string up to 120 characters")

    raw_pattern = str(entry.get("pattern") or "").strip()
    is_override = (not raw_pattern) and ("pattern" not in entry or (builtin_ids is not None and rid in builtin_ids))
    if is_override:
        conf = str(entry.get("confidence") or "medium").strip().lower()
        if conf not in VALID_CONFIDENCES:
            conf = "medium"
        return {
            "id": rid,
            "enabled": bool(entry.get("enabled", True)),
            "confidence": conf,
        }

    ok, reason = is_safe_regex_pattern(raw_pattern)
    if not ok:
        raise ValueError(f"Rule '{rid}': {reason}")

    start_pattern = str(entry.get("start_pattern") or "").strip()
    if start_pattern:
        ok_s, reason_s = is_safe_regex_pattern(start_pattern)
        if not ok_s:
            raise ValueError(f"Rule '{rid}' start_pattern: {reason_s}")

    scope = str(entry.get("scope") or "paragraph").strip().lower()
    if scope not in VALID_SCOPES:
        scope = "paragraph"
    position = str(entry.get("position") or "any").strip().lower()
    if position not in VALID_POSITIONS:
        position = "any"
    confidence = str(entry.get("confidence") or "medium").strip().lower()
    if confidence not in VALID_CONFIDENCES:
        confidence = "medium"

    default_max_chars = 3000 if scope in ("section", "chapter_tail") else 600
    try:
        max_chars = max(40, min(20000, int(entry.get("max_chars", default_max_chars))))
    except (TypeError, ValueError):
        max_chars = default_max_chars

    default_max_paras = 30 if scope == "section" else (16 if scope == "chapter_tail" else 1)
    try:
        max_paragraphs = max(1, min(200, int(entry.get("max_paragraphs", default_max_paras))))
    except (TypeError, ValueError):
        max_paragraphs = default_max_paras

    name_ru = str(entry.get("name_ru") or entry.get("name") or rid).strip()
    name_en = str(entry.get("name_en") or entry.get("name") or name_ru or rid).strip()
    category = str(entry.get("category") or "custom").strip().lower() or "custom"

    out = {
        "id": rid,
        "name_ru": name_ru,
        "name_en": name_en,
        "category": category,
        "scope": scope,
        "position": position,
        "max_chars": max_chars,
        "max_paragraphs": max_paragraphs,
        "confidence": confidence,
        "enabled": bool(entry.get("enabled", True)),
        "pattern": raw_pattern,
    }
    if start_pattern:
        out["start_pattern"] = start_pattern
    return out


def save_user_cleaner_rules(user_rules_path, entries, *, builtin_ids=None):
    """Валидирует и атомарно сохраняет пользовательские правила и переопределения в user_rules.json."""
    if not user_rules_path:
        raise ValueError("user_rules_path is required")
    clean_entries = []
    seen_ids = set()
    for item in entries or []:
        norm = _normalize_user_rule_entry(item, builtin_ids=builtin_ids)
        if norm["id"] in seen_ids:
            clean_entries = [e for e in clean_entries if e["id"] != norm["id"]]
        seen_ids.add(norm["id"])
        clean_entries.append(norm)

    parent = os.path.dirname(os.path.abspath(user_rules_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    payload = json.dumps(
        {"schema_version": RULES_SCHEMA_VERSION, "rules": clean_entries},
        ensure_ascii=False,
        indent=2,
    ) + "\n"
    from core.config import atomic_write_text

    atomic_write_text(user_rules_path, payload)
    return user_rules_path


def test_cleaner_rule_pattern(pattern, sample_text, *, start_pattern=""):
    """Проверяет regex-правило на ReDoS-безопасность и тестирует совпадение на образце текста."""
    raw = str(pattern or "").strip()
    ok, reason = is_safe_regex_pattern(raw)
    if not ok:
        return {"valid": False, "error": reason, "matched": False, "matches": []}

    raw_start = str(start_pattern or "").strip()
    start_compiled = None
    if raw_start:
        ok_s, reason_s = is_safe_regex_pattern(raw_start)
        if not ok_s:
            return {"valid": False, "error": reason_s, "matched": False, "matches": []}
        start_compiled = re.compile(raw_start)

    compiled = re.compile(raw)
    text = str(sample_text or "")[:20000]
    if not text:
        return {"valid": True, "error": "", "matched": False, "matches": []}

    if start_compiled is not None and not start_compiled.search(text):
        return {"valid": True, "error": "", "matched": False, "matches": []}

    found = []
    for m in compiled.finditer(text):
        snippet = m.group(0).strip() or m.group(0)
        found.append(snippet[:120])
        if len(found) >= 10:
            break
    return {
        "valid": True,
        "error": "",
        "matched": bool(found),
        "matches": found,
    }


def export_user_cleaner_rules(user_rules_path, dest_path):
    """Экспортирует пользовательские правила чистильщика в указанный JSON-файл."""
    raw = load_raw_user_rules(user_rules_path)
    return save_user_cleaner_rules(dest_path, raw)


def import_user_cleaner_rules(src_path, user_rules_path, *, bundled_path=None):
    """Импортирует правила чистильщика из JSON-файла в user_rules.json с проверкой безопасности."""
    if not src_path or not os.path.isfile(src_path):
        raise FileNotFoundError(f"File not found: {src_path}")
    if os.path.getsize(src_path) > MAX_RULES_FILE_BYTES:
        raise ValueError("Rules file exceeds maximum allowed size")

    with open(src_path, encoding="utf-8-sig") as fh:
        payload = json.load(fh)
    if isinstance(payload, dict) and isinstance(payload.get("rules"), list):
        incoming = payload["rules"]
    elif isinstance(payload, list):
        incoming = payload
    else:
        raise ValueError("Invalid rules JSON structure")

    builtin_rules = load_cleaner_rules(bundled_path=bundled_path, user_rules_path=None)
    builtin_ids = {r.id for r in builtin_rules}
    existing = load_raw_user_rules(user_rules_path)
    merged_by_id = {}
    ordered_ids = []
    for item in existing:
        rid = str(item.get("id") or "").strip()
        if rid:
            merged_by_id[rid] = item
            if rid not in ordered_ids:
                ordered_ids.append(rid)

    imported = 0
    skipped = 0
    for item in incoming:
        if not isinstance(item, dict):
            skipped += 1
            continue
        rid = str(item.get("id") or "").strip()
        if not rid:
            skipped += 1
            continue
        if "pattern" not in item and rid not in builtin_ids:
            skipped += 1
            continue
        try:
            norm = _normalize_user_rule_entry(item, builtin_ids=builtin_ids)
        except ValueError:
            skipped += 1
            continue
        if norm["id"] not in ordered_ids:
            ordered_ids.append(norm["id"])
        merged_by_id[norm["id"]] = norm
        imported += 1

    if imported > 0:
        save_user_cleaner_rules(
            user_rules_path,
            [merged_by_id[rid] for rid in ordered_ids if rid in merged_by_id],
            builtin_ids=builtin_ids,
        )
    return imported, skipped
