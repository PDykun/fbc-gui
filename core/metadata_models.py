"""Модели, константы и чистые хелперы для онлайн-подбора метаданных и обложек книг."""

import base64
import html
import re
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from xml.parsers import expat as _xml_expat

from core.fb2.common import HAS_LXML, LXML_ET
from core.fb2_genres import KNOWN_GENRE_CODES, normalize_genre_list
from core.fb2_processor import normalize_isbn
from core.fs_utils import decode_bytes_with_fallback
from core.updater import is_allowed_network_target, is_safe_http_url

MAX_JSON_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_COVER_IMAGE_BYTES = 12 * 1024 * 1024
DEFAULT_TIMEOUT_SEC = 8.0

DEFAULT_BOOK_PROVIDER_ORDER = ("fantlab", "litres", "openlibrary", "googlebooks", "opds")
DEFAULT_PROVIDER_ORDER = (
    "fantlab",
    "litres",
    "openlibrary",
    "googlebooks",
    "opds",
    "mangadex",
    "anilist",
    "comicvine",
    "metron",
)
DEFAULT_ENABLED_PROVIDERS = ("fantlab", "litres", "openlibrary")
DEFAULT_ENABLED_PROVIDERS_EN = ("openlibrary",)
COMIC_PROVIDER_IDS = ("mangadex", "anilist", "comicvine", "metron")
DEFAULT_COMIC_ENABLED_PROVIDERS = ("mangadex", "anilist", "openlibrary")


def get_default_enabled_providers(lang_code=None):
    """Возвращает провайдеров метаданных книг по умолчанию с учётом языка интерфейса."""
    code = str(lang_code or "").strip().lower()
    if not code:
        from core.i18n import LOCALE

        code = str(getattr(LOCALE, "lang_code", "ru") or "ru").strip().lower()
    if code.startswith("ru"):
        return DEFAULT_ENABLED_PROVIDERS
    return DEFAULT_ENABLED_PROVIDERS_EN
PROVIDER_LABELS = {
    "fantlab": "FantLab",
    "litres": "LitRes",
    "openlibrary": "Open Library",
    "googlebooks": "Google Books",
    "opds": "OPDS",
    "mangadex": "MangaDex",
    "anilist": "AniList",
    "comicvine": "ComicVine",
    "metron": "Metron",
}


def _https_url(host, path="", query=None):
    """Собирает безопасный HTTPS URL из хоста, пути и параметров запроса."""
    q_str = urllib.parse.urlencode(query) if query else ""
    return urllib.parse.urlunsplit(("https", host, path, q_str, ""))


_LANG_MAP = {
    "ru": "ru", "rus": "ru", "russian": "ru", "русский": "ru", "рус": "ru",
    "en": "en", "eng": "en", "english": "en", "английский": "en",
    "uk": "uk", "ukr": "uk", "ukrainian": "uk", "украинский": "uk",
    "be": "be", "bel": "be", "belarusian": "be", "белорусский": "be",
    "de": "de", "deu": "de", "ger": "de", "german": "de", "немецкий": "de",
    "fr": "fr", "fra": "fr", "fre": "fr", "french": "fr", "французский": "fr",
    "es": "es", "spa": "es", "spanish": "es", "испанский": "es",
    "it": "it", "ita": "it", "italian": "it", "итальянский": "it",
    "pl": "pl", "pol": "pl", "polish": "pl", "польский": "pl",
    "zh": "zh", "zho": "zh", "chi": "zh", "chinese": "zh", "китайский": "zh",
    "ja": "ja", "jpn": "ja", "japanese": "ja", "японский": "ja",
}

_GENRE_KEYWORD_RULES = (
    # Фантастика и фэнтези
    (("киберпанк", "cyberpunk"), "sf_cyberpunk"),
    (("космическая фантастика", "космоопера", "space opera"), "sf_space"),
    (("альтернативная история", "alternate history", "alternative history"), "sf_history"),
    (("боевая фантастика", "military science fiction", "military sf"), "sf_action"),
    (("эпическая фантастика", "эпическое фэнтези", "epic fantasy"), "sf_epic"),
    (("героическое фэнтези", "героическая фантастика", "heroic fantasy"), "sf_heroic"),
    (("детективная фантастика", "фантастический детектив"), "sf_detective"),
    (("социальная фантастика", "антиутопия", "dystopia"), "sf_social"),
    (("ужасы", "мистика", "хоррор", "horror", "gothic"), "sf_horror"),
    (("юмористическая фантастика", "юмористическое фэнтези", "comic fantasy"), "sf_humor"),
    (("фэнтези", "fantasy"), "sf_fantasy"),
    (("научная фантастика", "фантастика", "science fiction", "sci-fi"), "sf"),
    # Детективы и триллеры
    (("триллер", "thriller", "suspense"), "thriller"),
    (("шпионский детектив", "шпионский", "espionage", "spy"), "det_espionage"),
    (("исторический детектив", "historical mystery"), "det_history"),
    (("полицейский детектив", "police procedural"), "det_police"),
    (("иронический детектив", "cozy mystery"), "det_irony"),
    (("боевик", "action & adventure"), "det_action"),
    (("криминал", "криминальный", "crime"), "det_crime"),
    (("классический детектив", "classic mystery"), "det_classic"),
    (("детектив", "mystery", "detective"), "detective"),
    # Проза
    (("русская классика", "russian classics"), "prose_rus_classic"),
    (("советская классика", "soviet"), "prose_su_classics"),
    (("историческая проза", "исторический роман", "historical fiction"), "prose_history"),
    (("классическая проза", "классика", "classic literature", "classics"), "prose_classic"),
    (("современная проза", "современная литература", "contemporary fiction", "literary fiction"), "prose_contemporary"),
    (("проза", "fiction", "novel"), "prose"),
    # Любовные романы
    (("исторический любовный", "historical romance"), "love_history"),
    (("современный любовный", "contemporary romance"), "love_contemporary"),
    (("любовный роман", "любовные романы", "romance"), "love"),
    # Приключения
    (("вестерн", "western"), "adv_western"),
    (("морские приключения", "sea stories"), "adv_maritime"),
    (("путешествия", "travel"), "adv_geo"),
    (("приключения", "adventure"), "adventure"),
    # Детское
    (("сказки", "сказка", "fairy tales"), "child_tale"),
    (("детская фантастика", "juvenile fantasy", "young adult fantasy"), "child_sf"),
    (("детская литература", "детские книги", "children", "juvenile fiction"), "children"),
    # Поэзия и драматургия
    (("поэзия", "стихи", "poetry"), "poetry"),
    (("драматургия", "пьесы", "drama"), "dramaturgy"),
    # Наука, бизнес, IT, нон-фикшн
    (("программирование", "programming", "software engineering", "python", "algorithms"), "comp_programming"),
    (("компьютеры", "информатика", "computer science", "computers"), "computers"),
    (("бизнес", "экономика", "менеджмент", "business", "economics", "finance"), "sci_business"),
    (("психология", "саморазвитие", "psychology", "self-help"), "sci_psychology"),
    (("философия", "philosophy"), "sci_philosophy"),
    (("история", "history"), "sci_history"),
    (("политика", "политология", "political science"), "sci_politics"),
    (("медицина", "medicine"), "sci_medicine"),
    (("физика", "physics"), "sci_phys"),
    (("математика", "mathematics"), "sci_math"),
    (("биология", "biology"), "sci_biology"),
    (("научпоп", "научно-популярная", "science"), "science"),
    (("биография", "мемуары", "biography", "memoir", "autobiography"), "nonf_biography"),
    (("публицистика", "essays", "journalism"), "nonf_publicism"),
    (("документальная", "нон-фикшн", "nonfiction", "non-fiction"), "nonfiction"),
    (("религия", "religion"), "religion"),
    (("юмор", "сатира", "humor", "comedy"), "humor"),
    (("кулинария", "cooking"), "home_cooking"),
    # Комиксы и манга
    (("супергерои", "superhero", "superheroes"), "sf_action"),
    (("меха", "mecha"), "sf_cyberpunk"),
    (("исекай", "isekai"), "sf_fantasy"),
    (("повседневность", "slice of life"), "prose_contemporary"),
    (("сёнен", "shonen", "shounen", "сэйнэн", "seinen", "манга", "manga", "комикс", "comic", "graphic novel"), "adventure"),
)


@dataclass
class BookMetadataCandidate:
    """Нормализованный кандидат метаданных и обложек от онлайн-провайдера."""

    provider: str
    provider_id: str = ""
    source_url: str = ""
    title: str = ""
    first: str = ""
    last: str = ""
    mid: str = ""
    series: str = ""
    num: str = ""
    genres: list = field(default_factory=list)
    lang: str = ""
    annotation: str = ""
    translator_first: str = ""
    translator_last: str = ""
    translator_middle: str = ""
    publisher: str = ""
    isbn: str = ""
    year: str = ""
    manga: str = ""
    cover_urls: list = field(default_factory=list)
    score: float = 0.0

    def to_meta_patch(self):
        """Возвращает словарь полей, совместимый с форматом data['meta'] в FBC GUI."""
        patch = {
            "title": self.title,
            "first": self.first,
            "last": self.last,
            "mid": self.mid,
            "series": self.series,
            "num": self.num,
            "genres": list(self.genres),
            "lang": self.lang,
            "annotation": self.annotation,
            "translator_first": self.translator_first,
            "translator_last": self.translator_last,
            "translator_middle": self.translator_middle,
            "publisher": self.publisher,
            "isbn": self.isbn,
        }
        if self.manga:
            patch["manga"] = self.manga
        return patch


@dataclass
class LookupResult:
    """Агрегированный результат онлайн-поиска по всем выбранным провайдерам."""

    candidates: list = field(default_factory=list)
    errors: dict = field(default_factory=dict)


def clean_annotation_text(raw):
    """Очищает HTML и BB-теги (FantLab/LitRes) в чистый текст аннотации с абзацами."""
    if not raw:
        return ""
    text = str(raw)
    text = re.sub(r"<\s*br\s*/?\s*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</\s*(?:p|div|li|h[1-6])\s*>", "\n\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(
        r"\[/?(?:b|i|u|s|p|quote|spoiler|url|color|size|left|right|center)(?:=[^\]]*)?\]",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = html.unescape(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    paras = []
    for chunk in re.split(r"\n{2,}", text):
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in chunk.split("\n")]
        cleaned_chunk = "\n".join(ln for ln in lines if ln)
        if cleaned_chunk:
            paras.append(cleaned_chunk)
    return "\n\n".join(paras).strip()


def split_author_name(full_name):
    """Разбирает строку имени автора в кортеж (first, mid, last)."""
    raw = re.sub(r"\s+", " ", str(full_name or "")).strip()
    if not raw:
        return "", "", ""
    if "," in raw:
        left, right = [p.strip() for p in raw.split(",", 1)]
        r_parts = right.split()
        if not r_parts:
            return "", "", left
        if len(r_parts) == 1:
            return r_parts[0], "", left
        return r_parts[0], " ".join(r_parts[1:]), left

    parts = raw.split()
    if len(parts) == 1:
        return "", "", parts[0]
    if len(parts) == 2:
        return parts[0], "", parts[1]
    if re.search(r"(?:ович|евич|ич|овна|евна|ична|инична)$", parts[2], re.IGNORECASE):
        return parts[1], parts[2], parts[0]
    return parts[0], " ".join(parts[1:-1]), parts[-1]


def normalize_lang_code(raw):
    """Приводит код или название языка к 2-буквенному коду FB2 (ru, en, ...)."""
    if not raw:
        return ""
    token = str(raw).strip().lower().replace("_", "-")
    if "-" in token:
        token = token.split("-", 1)[0]
    if token in _LANG_MAP:
        return _LANG_MAP[token]
    if re.fullmatch(r"[a-z]{2}", token):
        return token
    return ""


def map_external_genres_to_fb2(raw_genres):
    """Преобразует внешние жанры/темы в канонические коды FictionBook 2.1."""
    if not raw_genres:
        return []
    items = [raw_genres] if isinstance(raw_genres, str) else list(raw_genres)

    mapped = []
    for item in items:
        raw_str = str(item or "").strip().lower()
        if not raw_str:
            continue
        if raw_str in KNOWN_GENRE_CODES:
            mapped.append(raw_str)
            continue
        for keywords, fb2_code in _GENRE_KEYWORD_RULES:
            if any(kw in raw_str for kw in keywords):
                mapped.append(fb2_code)
                break
    return normalize_genre_list(mapped)[:5]


def _normalize_compare_text(text):
    cleaned = re.sub(r"[^0-9a-zа-яё]+", " ", str(text or "").lower().replace("ё", "е"))
    return re.sub(r"\s+", " ", cleaned).strip()


_COMIC_YEAR_RE = re.compile(r"[\(\[]\s*((?:19|20)\d{2})\s*[\)\]]")
_COMIC_NUM_RE = re.compile(
    r"(?:^|[\s._\-])(?:vol(?:ume)?|v|том|т|book|ch(?:apter)?|вып(?:уск)?|#)\.?\s*0*(\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)


def _normalize_num_token(raw):
    val = str(raw or "").strip().lstrip("#")
    if not val:
        return ""
    if re.fullmatch(r"0+\d+", val):
        return str(int(val))
    return val


def parse_comic_query(title="", series="", num=""):
    """Извлекает (series_name, volume_or_issue_num, year) из заголовка и полей комикса."""
    explicit_series = str(series or "").strip()
    explicit_num = _normalize_num_token(num)
    raw_title = str(title or "").strip()

    year = ""
    m_yr = _COMIC_YEAR_RE.search(raw_title)
    if m_yr:
        year = m_yr.group(1)
        raw_title = (raw_title[: m_yr.start()] + " " + raw_title[m_yr.end() :]).strip()

    parsed_num = explicit_num
    cleaned = raw_title
    m_num = _COMIC_NUM_RE.search(cleaned)
    if m_num:
        if not parsed_num:
            parsed_num = _normalize_num_token(m_num.group(1))
        cleaned = (cleaned[: m_num.start()] + " " + cleaned[m_num.end() :]).strip()
    elif not parsed_num:
        m_tail = re.search(r"\s+0*(\d{1,4})$", cleaned)
        if m_tail and len(cleaned[: m_tail.start()].strip()) >= 3:
            parsed_num = _normalize_num_token(m_tail.group(1))
            cleaned = cleaned[: m_tail.start()].strip()

    cleaned = re.sub(r"[\s._\-:–—]+$", "", cleaned).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    final_series = explicit_series or cleaned or str(title or "").strip()
    return final_series, parsed_num, year


def score_candidate(candidate, query_title="", query_author="", query_isbn="", query_series="", query_num=""):
    """Оценивает релевантность кандидата в диапазоне [0.0, 1.0]."""
    norm_q_isbn = normalize_isbn(query_isbn)
    norm_c_isbn = normalize_isbn(candidate.isbn)

    q_title = _normalize_compare_text(query_title)
    parsed_series, parsed_num, _yr = parse_comic_query(query_title, query_series, query_num)
    q_series = _normalize_compare_text(parsed_series)
    c_title = _normalize_compare_text(candidate.title)
    c_series = _normalize_compare_text(candidate.series)
    q_author = _normalize_compare_text(query_author)
    c_author = _normalize_compare_text(" ".join(p for p in (candidate.last, candidate.first) if p))

    def _pair_sim(a, b):
        if not (a and b):
            return 0.0
        sim = SequenceMatcher(None, a, b).ratio()
        if a in b or b in a:
            sim = max(sim, 0.85)
        return sim

    title_sim = max(
        _pair_sim(q_title, c_title),
        _pair_sim(q_series, c_title),
        _pair_sim(q_series, c_series),
    )

    author_sim = 0.0
    if q_author and c_author:
        q_tokens = set(q_author.split())
        c_tokens = set(c_author.split())
        if q_tokens & c_tokens:
            author_sim = max(
                len(q_tokens & c_tokens) / max(1, len(q_tokens)),
                SequenceMatcher(None, q_author, c_author).ratio(),
            )
        else:
            author_sim = SequenceMatcher(None, q_author, c_author).ratio()

    isbn_exact = bool(norm_q_isbn and norm_c_isbn and norm_q_isbn == norm_c_isbn)

    if norm_q_isbn:
        score = (0.55 if isbn_exact else 0.0) + 0.25 * title_sim + 0.12 * author_sim
    elif (q_title or q_series) and q_author:
        score = 0.62 * title_sim + 0.30 * author_sim
    elif q_title or q_series:
        score = 0.85 * title_sim
    elif q_author:
        score = 0.80 * author_sim
    else:
        score = 0.30

    c_num = _normalize_num_token(candidate.num)
    if parsed_num and c_num and parsed_num == c_num:
        score += 0.06

    completeness = 0.0
    if candidate.cover_urls:
        completeness += 0.04
    if candidate.annotation:
        completeness += 0.02
    if candidate.series:
        completeness += 0.01
    if candidate.genres:
        completeness += 0.01

    return round(min(1.0, max(0.0, score + completeness)), 4)


def _mask_secrets_in_text(text):
    """Маскирует API-ключи и Basic-токены в сообщениях об ошибках и логах."""
    s = str(text or "")
    s = re.sub(r"([?&](?:api_)?key=)[^&\s'\"]+", r"\1***", s, flags=re.IGNORECASE)
    s = re.sub(r"(Basic\s+)[A-Za-z0-9+/=]+", r"\1***", s, flags=re.IGNORECASE)
    return s


def _basic_auth_header(username, password):
    user = str(username or "")
    pwd = str(password or "")
    if not user and not pwd:
        return {}
    token = base64.b64encode(f"{user}:{pwd}".encode()).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def _same_origin(url_a, url_b):
    try:
        pa = urllib.parse.urlsplit(str(url_a or ""))
        pb = urllib.parse.urlsplit(str(url_b or ""))
        if not pa.scheme or not pa.netloc or not pb.scheme or not pb.netloc:
            return False
        return pa.scheme.lower() == pb.scheme.lower() and pa.netloc.lower() == pb.netloc.lower()
    except Exception:
        return False


def _is_private_opds_url(url):
    """Возвращает True, если исходный OPDS URL указывает на приватный/loopback-хост (не link-local/multicast)."""
    raw = str(url or "").strip()
    if not raw or not is_safe_http_url(raw, allow_relative=False, require_https=False):
        return False
    return (
        not is_allowed_network_target(raw, allow_private=False)
        and is_allowed_network_target(raw, allow_private=True)
    )


_OPDS_XML_ILLEGAL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_OPDS_BARE_AMP_RE = re.compile(r"&(?!#(?:\d+|x[0-9a-fA-F]+);|[A-Za-z][A-Za-z0-9._-]*;)")
_OPDS_XML_DECL_ENC_RE = re.compile(r'(<\?xml\b[^>]*?encoding\s*=\s*)(["\'])[^"\']+\2', re.IGNORECASE)
_OPDS_XML_ENCODING_RE = re.compile(rb'encoding\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)


def _recover_opds_xml(raw_bytes):
    """Пытается восстановить битый OPDS/OpenSearch XML (голые &, управляющие символы, незакрытые теги)."""
    m_enc = _OPDS_XML_ENCODING_RE.search(raw_bytes[:256])
    declared = m_enc.group(1).decode("ascii", errors="ignore").strip() if m_enc else None
    text = decode_bytes_with_fallback(raw_bytes, declared_encoding=declared, detect_bomless_utf16=False)
    low_text = text.lower()
    if "<!doctype" in low_text or "<!entity" in low_text:
        raise ValueError("XML DOCTYPE/ENTITY declarations are not allowed")

    cleaned = _OPDS_XML_ILLEGAL_CHARS_RE.sub("", text)
    cleaned = _OPDS_BARE_AMP_RE.sub("&amp;", cleaned)
    cleaned = _OPDS_XML_DECL_ENC_RE.sub(r"\1\2utf-8\2", cleaned, count=1)
    cleaned_bytes = cleaned.encode("utf-8")

    try:
        return ET.fromstring(cleaned_bytes)
    except ET.ParseError:
        pass

    if HAS_LXML and LXML_ET is not None:
        try:
            parser = LXML_ET.XMLParser(
                recover=True,
                resolve_entities=False,
                no_network=True,
                load_dtd=False,
                huge_tree=False,
            )
            l_root = LXML_ET.fromstring(cleaned_bytes, parser=parser)
            if l_root is not None:
                return ET.fromstring(LXML_ET.tostring(l_root, encoding="utf-8"))
        except Exception:
            pass
    return None


def _safe_parse_xml(raw_bytes, *, max_bytes=MAX_JSON_RESPONSE_BYTES):
    """Безопасно парсит XML (OPDS/OpenSearch) с защитой от XXE и Billion Laughs (включая UTF-16/UTF-32)."""
    if not raw_bytes:
        raise ValueError("Empty XML response")
    if len(raw_bytes) > max_bytes:
        raise ValueError("XML response exceeds size limit")
    lower_head = raw_bytes[:65536].lower()
    if b"<!doctype" in lower_head or b"<!entity" in lower_head:
        raise ValueError("XML DOCTYPE/ENTITY declarations are not allowed")

    def _reject_doctype(*_args):
        raise ValueError("XML DOCTYPE/ENTITY declarations are not allowed")

    expat_parser = _xml_expat.ParserCreate()
    expat_parser.StartDoctypeDeclHandler = _reject_doctype
    expat_parser.EntityDeclHandler = _reject_doctype
    try:
        expat_parser.Parse(raw_bytes, True)
    except _xml_expat.ExpatError:
        pass
    try:
        return ET.fromstring(raw_bytes)
    except ET.ParseError:
        recovered = _recover_opds_xml(raw_bytes)
        if recovered is not None:
            return recovered
        raise


def _xml_local_name(tag):
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _to_https_url(url, base_host=""):
    raw = str(url or "").strip()
    if not raw:
        return ""
    if raw.startswith("//"):
        raw = "https:" + raw
    elif raw.startswith("/") and base_host:
        raw = _https_url(base_host, raw)
    elif raw.lower().startswith("http://"):
        raw = "https://" + raw[7:]
    return raw if is_safe_http_url(raw, allow_relative=False, require_https=True) else ""


def _resolve_opds_url(href, base_url):
    raw = str(href or "").strip()
    if not raw:
        return ""
    resolved = urllib.parse.urljoin(str(base_url or ""), raw)
    return resolved if is_safe_http_url(resolved, allow_relative=False, require_https=False) else ""


def _detect_image_mime_from_bytes(raw_bytes):
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw_bytes.startswith(b"RIFF") and raw_bytes[8:12] == b"WEBP":
        return "image/webp"
    if raw_bytes.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return ""
