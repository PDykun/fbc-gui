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
