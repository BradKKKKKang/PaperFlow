from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

ISO_UTC_FMT = "%Y-%m-%dT%H:%M:%SZ"
MIN_VALID_YEAR = 1990
MAX_VALID_YEAR = 2099
_MIN_EPOCH_SEC = int(datetime(MIN_VALID_YEAR, 1, 1, tzinfo=timezone.utc).timestamp())
_MAX_EPOCH_SEC = int(datetime(MAX_VALID_YEAR, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())

# Standard RFC 5322 & common global timezone abbreviations -> UTC offset in minutes.
_TZ_OFFSETS_MIN: dict[str, int] = {
    "UTC": 0,
    "GMT": 0,
    "Z": 0,
    "WET": 0,
    "BST": 60,
    "WEST": 60,
    "CET": 60,
    "CEST": 120,
    "EET": 120,
    "EEST": 180,
    "MSK": 180,
    "IST": 330,
    "HKT": 480,
    "SGT": 480,
    "JST": 540,
    "KST": 540,
    "AEST": 600,
    "AEDT": 660,
    "NZST": 720,
    "NZDT": 780,
    "EST": -300,
    "EDT": -240,
    "CST": -360,
    "CDT": -300,
    "MST": -420,
    "MDT": -360,
    "PST": -480,
    "PDT": -420,
    "AKST": -540,
    "AKDT": -480,
    "HST": -600,
}

_KNOWN_TZ_ALT = "|".join(sorted(_TZ_OFFSETS_MIN.keys(), key=len, reverse=True))

_MONTH_MAP: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_MONTH_PATTERN = (
    r"January|February|March|April|May|June|July|August|September|October|November|December|"
    r"Sept|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
)

_PREFIX_LABEL_RE = re.compile(
    r"^(?:published(?:\s+on)?|posted(?:\s+on)?|date(?:\s+published)?|created(?:\s+on)?|"
    r"updated(?:\s+on)?|release\s+date|publication\s+date|发布于|发表于|发布时间|日期|时间)"
    r"\s*[:：\-]?\s*",
    re.IGNORECASE,
)

# ISO-8601 and YYYY/MM/DD or YYYY.MM.DD with optional time and timezone
_ISO_FULL_RE = re.compile(
    rf"^(?P<y>\d{{4}})[-/.](?P<m>\d{{1,2}})[-/.](?P<d>\d{{1,2}})"
    rf"(?:[T\s]+(?P<H>\d{{1,2}}):(?P<M>\d{{2}})(?::(?P<S>\d{{2}}))?(?:[.,]\d+)?"
    rf"\s*(?P<tz>Z|[+-]\d{{2}}:?\d{{2}}|{_KNOWN_TZ_ALT})?)?$",
    re.IGNORECASE,
)

# Standalone ISO / numeric YYYY-MM-DD in free text (avoids version numbers like 1.2024.10.31 or 2025.11.17.42)
_ISO_IN_TEXT_RE = re.compile(
    r"(?<![\d.\w])(?P<y>(?:19|20)\d{2})([-/.])(?P<m>0?[1-9]|1[0-2])\2(?P<d>0?[1-9]|[12]\d|3[01])"
    rf"(?:[T\s]+(?P<H>[01]?\d|2[0-3]):(?P<M>[0-5]\d)(?::(?P<S>[0-5]\d))?(?:[.,]\d+)?"
    rf"\s*(?P<tz>Z|[+-]\d{{2}}:?\d{{2}}|{_KNOWN_TZ_ALT}))?(?!\d|\.\d)",
    re.IGNORECASE,
)

# English: "October 31, 2024", "Oct 31,2024", "Apr 22, 2025", "Apr. 22nd, 2025", "February 24, 2026"
_EN_MDY_RE = re.compile(
    rf"\b(?P<mon>{_MONTH_PATTERN})\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?:,\s*|\s+)(?P<y>(?:19|20)\d{{2}})\b"
    rf"(?:(?:\s*,?\s*|\s+at\s+)(?P<H>\d{{1,2}}):(?P<M>\d{{2}})(?::(?P<S>\d{{2}}))?"
    rf"(?:\s*(?P<ampm>AM|PM))?(?:\s*(?P<tz>Z|[+-]\d{{2}}:?\d{{2}}|{_KNOWN_TZ_ALT}))?)?",
    re.IGNORECASE,
)

# English day-first: "31 October 2024", "22nd Apr. 2025", "24 Feb 2026"
_EN_DMY_RE = re.compile(
    rf"\b(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<mon>{_MONTH_PATTERN})\.?(?:,\s*|\s+)(?P<y>(?:19|20)\d{{2}})\b"
    rf"(?:(?:\s*,?\s*|\s+at\s+)(?P<H>\d{{1,2}}):(?P<M>\d{{2}})(?::(?P<S>\d{{2}}))?"
    rf"(?:\s*(?P<ampm>AM|PM))?(?:\s*(?P<tz>Z|[+-]\d{{2}}:?\d{{2}}|{_KNOWN_TZ_ALT}))?)?",
    re.IGNORECASE,
)

# Chinese / CJK: "2025年11月17日", "2025年1月5日 14:30"
_CJK_DATE_RE = re.compile(
    r"(?P<y>(?:19|20)\d{2})\s*年\s*(?P<m>\d{1,2})\s*月\s*(?P<d>\d{1,2})\s*日"
    r"(?:\s*(?P<H>\d{1,2}):(?P<M>\d{2})(?::(?P<S>\d{2}))?)?"
)

# Month + Year only (used ONLY when allow_month_only=True, e.g. <time> or date-labeled element)
_EN_MY_RE = re.compile(
    rf"\b(?P<mon>{_MONTH_PATTERN})\.?(?:,\s*|\s+)(?P<y>(?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)
_ISO_YM_RE = re.compile(r"^(?P<y>(?:19|20)\d{2})-(?P<m>0[1-9]|1[0-2])$")

# Explicitly labeled publication dates in free text (ignores "Updated:")
_LABELED_PUB_TEXT_RE = re.compile(
    r"(?:published(?:\s+on)?|posted(?:\s+on)?|publish(?:ed)?\s+date|release\s+date|"
    r"publication\s+date|date\s*[:：]|发布于|发表于|发布时间)\s*[:：]?\s*([^\n\r|•·]{6,50})",
    re.IGNORECASE,
)

# Copyright / boilerplate lines to ignore during free-text scanning
_COPYRIGHT_LINE_RE = re.compile(r"(?:©|&copy;|\bcopyright\b|\ball rights reserved\b)", re.IGNORECASE)

# URL path date fallback: /2025/11/17/ or /2025-11-17-slug
_URL_DATE_RE = re.compile(
    r"(?:^|/)(?P<y>(?:19|20)\d{2})[-/](?P<m>0[1-9]|1[0-2])[-/](?P<d>0[1-9]|[12]\d|3[01])(?:/|$|[-_?])"
)

# RFC 2822 trailing timezone abbreviation replacement
_RFC_TZ_END_RE = re.compile(r"\b([A-Za-z]{2,5})\s*$")
_FOUR_DIGIT_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")

# Malformed JSON-LD / Next.js hydration fallback regexes
_JSONLD_PUB_RE = re.compile(r'"(?:datePublished|dateCreated|uploadDate)"\s*:\s*"([^"]{6,64})"')
_HYDRATION_PUB_RE = re.compile(
    r'(?:\\?")?(?:datePublished|publishedAt|published_at|publishDate|pubDate|publicationDate)(?:\\?")?\s*:\s*(?:\\?")([^"\\]{6,64})(?:\\?")'
)

# Meta tag keys in strict priority order (all lowercase)
_META_DATE_KEYS: tuple[str, ...] = (
    "article:published_time",
    "og:published_time",
    "datepublished",
    "publish_date",
    "publishdate",
    "pubdate",
    "publication_date",
    "dc.date.issued",
    "dcterms.issued",
    "dc.date.created",
    "dcterms.created",
    "dc.date",
    "sailthru.date",
    "parsely-pub-date",
    "citation_publication_date",
    "citation_date",
    "citation_online_date",
    "date",
    "created",
    "release_date",
)

_ARTICLE_LD_TYPES = {
    "article",
    "blogposting",
    "newsarticle",
    "scholarlyarticle",
    "techarticle",
    "report",
    "posting",
    "socialmediaposting",
    "liveblogposting",
}
_PAGE_LD_TYPES = {"webpage", "itempage", "collectionpage"}

_EXCLUDED_ANCESTOR_TAGS = {"footer", "nav", "aside"}
_EXCLUDED_ATTR_RE = re.compile(
    r"\b(?:related|recent[-_]?posts?|more[-_]?posts?|sidebar|comments?|footer|nav|navbar|"
    r"recommend(?:ed)?|copyright|breadcrumb|pagination)\b",
    re.IGNORECASE,
)
_PUBLISH_HINT_RE = re.compile(
    r"(?:publish|posted|created|entry[-_]?date|post[-_]?date|article[-_]?date|blog[-_]?date|pubdate)",
    re.IGNORECASE,
)
_MODIFIED_HINT_RE = re.compile(r"(?:updated|modified|datemodified)", re.IGNORECASE)
_DATE_CLASS_RE = re.compile(
    r"(?:^|[-_\s])(?:date|time|publish(?:ed)?|posted|byline|timestamp|post[-_]?meta|article[-_]?meta|hero[-_]?meta)(?:$|[-_\s])",
    re.IGNORECASE,
)


def _offset_str_from_minutes(minutes: int) -> str:
    sign = "+" if minutes >= 0 else "-"
    abs_m = abs(minutes)
    return f"{sign}{abs_m // 60:02d}{abs_m % 60:02d}"


def _parse_tz(tz_str: str | None) -> timezone:
    if not tz_str:
        return timezone.utc
    s = tz_str.strip().upper()
    if s in ("Z", "UTC", "GMT"):
        return timezone.utc
    if s in _TZ_OFFSETS_MIN:
        return timezone(timedelta(minutes=_TZ_OFFSETS_MIN[s]))
    m = re.match(r"^([+-])(\d{2}):?(\d{2})$", s)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        hours, mins = int(m.group(2)), int(m.group(3))
        if hours <= 23 and mins <= 59:
            return timezone(timedelta(minutes=sign * (hours * 60 + mins)))
    return timezone.utc


def _build_utc_dt(
    year: int,
    month: int,
    day: int,
    hour: int = 0,
    minute: int = 0,
    second: int = 0,
    tz: timezone = timezone.utc,
    *,
    max_date: datetime | None = None,
) -> datetime | None:
    if not (MIN_VALID_YEAR <= year <= MAX_VALID_YEAR):
        return None
    try:
        dt = datetime(year, month, day, hour, minute, second, tzinfo=tz).astimezone(timezone.utc)
    except ValueError:
        return None
    if not (MIN_VALID_YEAR <= dt.year <= MAX_VALID_YEAR):
        return None
    if max_date is not None and dt > max_date:
        return None
    return dt.replace(microsecond=0)


def _extract_hms_tz(m: re.Match[str]) -> tuple[int, int, int, timezone]:
    gd = m.groupdict()
    hour = int(gd["H"]) if gd.get("H") else 0
    minute = int(gd["M"]) if gd.get("M") else 0
    second = int(gd["S"]) if gd.get("S") else 0
    ampm = (gd.get("ampm") or "").upper()
    if ampm == "PM" and 1 <= hour <= 11:
        hour += 12
    elif ampm == "AM" and hour == 12:
        hour = 0
    tz = _parse_tz(gd.get("tz"))
    return hour, minute, second, tz


def _clean_date_string(raw: str) -> str:
    s = raw.replace("\u00a0", " ").replace("\u200b", "").replace("\ufeff", "")
    s = " ".join(s.strip().split())
    return s


def parse_to_utc_datetime(
    raw: Any,
    *,
    allow_month_only: bool = False,
    max_date: datetime | None = None,
) -> datetime | None:
    """Parse any supported date representation into a UTC-aware datetime (microsecond=0).

    Returns None if empty, invalid, or unparseable. NEVER falls back to datetime.now().
    """
    if raw is None or isinstance(raw, bool):
        return None

    if isinstance(raw, datetime):
        dt = raw.astimezone(timezone.utc) if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
        dt = dt.replace(microsecond=0)
        if not (MIN_VALID_YEAR <= dt.year <= MAX_VALID_YEAR):
            return None
        if max_date is not None and dt > max_date:
            return None
        return dt

    if isinstance(raw, date):
        return _build_utc_dt(raw.year, raw.month, raw.day, max_date=max_date)

    if isinstance(raw, time.struct_time):
        return _build_utc_dt(
            raw.tm_year, raw.tm_mon, raw.tm_mday, raw.tm_hour, raw.tm_min, raw.tm_sec, max_date=max_date
        )

    if isinstance(raw, (int, float)):
        val = float(raw)
        if val > 1e12:  # milliseconds
            val /= 1000.0
        if _MIN_EPOCH_SEC <= val <= _MAX_EPOCH_SEC:
            dt = datetime.fromtimestamp(val, tz=timezone.utc).replace(microsecond=0)
            if max_date is not None and dt > max_date:
                return None
            return dt
        return None

    if not isinstance(raw, str):
        return None

    s = _clean_date_string(raw)
    if not s:
        return None

    s = _PREFIX_LABEL_RE.sub("", s).strip().rstrip(".")
    if not s:
        return None

    # 1. Pure numeric strings: 10/13-digit Unix epoch or 8-digit YYYYMMDD (never bare 4-digit year)
    if s.isdigit():
        if len(s) == 8:
            return _build_utc_dt(int(s[:4]), int(s[4:6]), int(s[6:8]), max_date=max_date)
        if len(s) in (10, 13):
            return parse_to_utc_datetime(int(s), max_date=max_date)
        return None

    # 2. ISO-8601 & YYYY[-/.]M[-/.]D with optional time & offset
    m = _ISO_FULL_RE.match(s)
    if m:
        hour, minute, second, tz = _extract_hms_tz(m)
        return _build_utc_dt(
            int(m.group("y")), int(m.group("m")), int(m.group("d")), hour, minute, second, tz, max_date=max_date
        )

    # 3. CJK date ("2025年11月17日", optional time)
    m = _CJK_DATE_RE.fullmatch(s)
    if m:
        hour, minute, second, tz = _extract_hms_tz(m)
        return _build_utc_dt(
            int(m.group("y")), int(m.group("m")), int(m.group("d")), hour, minute, second, tz, max_date=max_date
        )

    # 4. English Month Day, Year ("October 31, 2024", "Apr 22, 2025", "February 24, 2026")
    m = _EN_MDY_RE.fullmatch(s)
    if m:
        mon = _MONTH_MAP[m.group("mon").lower()]
        hour, minute, second, tz = _extract_hms_tz(m)
        return _build_utc_dt(
            int(m.group("y")), mon, int(m.group("d")), hour, minute, second, tz, max_date=max_date
        )

    # 5. English Day Month Year ("31 October 2024", "24 Feb 2026")
    m = _EN_DMY_RE.fullmatch(s)
    if m:
        mon = _MONTH_MAP[m.group("mon").lower()]
        hour, minute, second, tz = _extract_hms_tz(m)
        return _build_utc_dt(
            int(m.group("y")), mon, int(m.group("d")), hour, minute, second, tz, max_date=max_date
        )

    # 6. RFC 2822 / RSS 2.0 pubDate (e.g. "Thu, 31 Oct 2024 14:30:00 GMT" or "... PST")
    if _FOUR_DIGIT_YEAR_RE.search(s):
        rfc_candidate = s
        tz_m = _RFC_TZ_END_RE.search(rfc_candidate)
        if tz_m:
            abbr = tz_m.group(1).upper()
            if abbr in _TZ_OFFSETS_MIN:
                offset_str = _offset_str_from_minutes(_TZ_OFFSETS_MIN[abbr])
                rfc_candidate = rfc_candidate[: tz_m.start()] + offset_str
        try:
            dt = parsedate_to_datetime(rfc_candidate)
            if dt is not None:
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                else:
                    dt = dt.astimezone(timezone.utc)
                dt = dt.replace(microsecond=0)
                if MIN_VALID_YEAR <= dt.year <= MAX_VALID_YEAR:
                    if max_date is None or dt <= max_date:
                        return dt
        except Exception:
            pass

    # 7. Optional Month + Year fallback (only when caller explicitly allows it)
    if allow_month_only:
        m = _ISO_YM_RE.match(s)
        if m:
            return _build_utc_dt(int(m.group("y")), int(m.group("m")), 1, max_date=max_date)
        m = _EN_MY_RE.fullmatch(s)
        if m:
            mon = _MONTH_MAP[m.group("mon").lower()]
            return _build_utc_dt(int(m.group("y")), mon, 1, max_date=max_date)

    return None


def parse_and_normalize_date(
    raw: Any,
    *,
    allow_month_only: bool = False,
    max_date: datetime | None = None,
) -> str:
    """Normalize any valid date input to strict sortable UTC ISO-8601 `YYYY-MM-DDTHH:MM:SSZ`.

    Returns `""` if empty, invalid, or unparseable. NEVER substitutes `datetime.now()`.
    """
    dt = parse_to_utc_datetime(raw, allow_month_only=allow_month_only, max_date=max_date)
    return dt.strftime(ISO_UTC_FMT) if dt else ""


def normalize_rss_entry_date(entry: Any) -> str:
    """Extract and normalize publication date from a feedparser entry dict/object.

    Prefers original publication fields over update fields; returns `""` if absent.
    """
    if entry is None:
        return ""
    getter = entry.get if hasattr(entry, "get") else lambda k, d=None: getattr(entry, k, d)
    for key in ("published", "published_parsed", "dc_date", "created", "updated", "updated_parsed"):
        val = getter(key)
        if val:
            norm = parse_and_normalize_date(val)
            if norm:
                return norm
    return ""


def extract_url_publish_date(url: str, *, max_date: datetime | None = None) -> str:
    """Extract a `YYYY/MM/DD` or `YYYY-MM-DD` publication date embedded in a URL path."""
    if not url:
        return ""
    path = urlparse(url).path or ""
    m = _URL_DATE_RE.search(path)
    if not m:
        return ""
    dt = _build_utc_dt(int(m.group("y")), int(m.group("m")), int(m.group("d")), max_date=max_date)
    return dt.strftime(ISO_UTC_FMT) if dt else ""


def extract_text_publish_date(
    text: str,
    *,
    max_chars: int = 3500,
    allow_month_only: bool = False,
    max_date: datetime | None = None,
) -> str:
    """Extract the earliest valid publication date near the top of plain text or Markdown."""
    if not text:
        return ""

    snippet_lines = [
        ln for ln in text[:max_chars].splitlines() if not _COPYRIGHT_LINE_RE.search(ln)
    ]
    snippet = "\n".join(snippet_lines)
    if not snippet.strip():
        return ""

    # Pass 1: Explicitly labeled publish dates ("Published: October 31, 2024", "发布于 2025年11月17日")
    for lm in _LABELED_PUB_TEXT_RE.finditer(snippet):
        frag = lm.group(1).strip()
        norm = parse_and_normalize_date(frag, allow_month_only=allow_month_only, max_date=max_date)
        if norm:
            return norm
        inner = _find_earliest_date_in_snippet(frag, allow_month_only=allow_month_only, max_date=max_date)
        if inner:
            return inner

    # Pass 2: Earliest clean date expression in top-of-page text
    return _find_earliest_date_in_snippet(snippet, allow_month_only=allow_month_only, max_date=max_date)


def _find_earliest_date_in_snippet(
    snippet: str,
    *,
    allow_month_only: bool = False,
    max_date: datetime | None = None,
) -> str:
    candidates: list[tuple[int, datetime]] = []

    for m in _EN_MDY_RE.finditer(snippet):
        mon = _MONTH_MAP[m.group("mon").lower()]
        hour, minute, second, tz = _extract_hms_tz(m)
        dt = _build_utc_dt(int(m.group("y")), mon, int(m.group("d")), hour, minute, second, tz, max_date=max_date)
        if dt:
            candidates.append((m.start(), dt))

    for m in _EN_DMY_RE.finditer(snippet):
        mon = _MONTH_MAP[m.group("mon").lower()]
        hour, minute, second, tz = _extract_hms_tz(m)
        dt = _build_utc_dt(int(m.group("y")), mon, int(m.group("d")), hour, minute, second, tz, max_date=max_date)
        if dt:
            candidates.append((m.start(), dt))

    for m in _ISO_IN_TEXT_RE.finditer(snippet):
        hour, minute, second, tz = _extract_hms_tz(m)
        dt = _build_utc_dt(
            int(m.group("y")), int(m.group("m")), int(m.group("d")), hour, minute, second, tz, max_date=max_date
        )
        if dt:
            candidates.append((m.start(), dt))

    for m in _CJK_DATE_RE.finditer(snippet):
        hour, minute, second, tz = _extract_hms_tz(m)
        dt = _build_utc_dt(
            int(m.group("y")), int(m.group("m")), int(m.group("d")), hour, minute, second, tz, max_date=max_date
        )
        if dt:
            candidates.append((m.start(), dt))

    if candidates:
        candidates.sort(key=lambda pair: pair[0])
        return candidates[0][1].strftime(ISO_UTC_FMT)

    if allow_month_only:
        for m in _EN_MY_RE.finditer(snippet):
            mon = _MONTH_MAP[m.group("mon").lower()]
            dt = _build_utc_dt(int(m.group("y")), mon, 1, max_date=max_date)
            if dt:
                return dt.strftime(ISO_UTC_FMT)

    return ""


def _collect_jsonld_nodes(obj: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(obj, dict):
        out.append(obj)
        for key in ("@graph", "mainEntity", "mainEntityOfPage", "blogPost", "hasPart", "itemListElement"):
            if key in obj:
                _collect_jsonld_nodes(obj[key], out)
    elif isinstance(obj, list):
        for elem in obj:
            _collect_jsonld_nodes(elem, out)


def _node_types(node: dict[str, Any]) -> set[str]:
    raw_t = node.get("@type")
    if isinstance(raw_t, str):
        return {raw_t.lower().rsplit("/", 1)[-1]}
    if isinstance(raw_t, list):
        return {str(x).lower().rsplit("/", 1)[-1] for x in raw_t if isinstance(x, str)}
    return set()


def _extract_from_jsonld(soup: BeautifulSoup, *, max_date: datetime | None = None) -> str:
    article_nodes: list[dict[str, Any]] = []
    page_nodes: list[dict[str, Any]] = []
    other_nodes: list[dict[str, Any]] = []
    raw_fallback_texts: list[str] = []

    for script in soup.find_all("script"):
        stype = str(script.get("type") or "").lower()
        if "ld+json" not in stype:
            continue
        text = script.string or script.get_text() or ""
        text = text.strip()
        if not text:
            continue
        try:
            payload = json.loads(text)
        except Exception:
            raw_fallback_texts.append(text)
            continue

        nodes: list[dict[str, Any]] = []
        _collect_jsonld_nodes(payload, nodes)
        for node in nodes:
            types = _node_types(node)
            if types & _ARTICLE_LD_TYPES:
                article_nodes.append(node)
            elif types & _PAGE_LD_TYPES:
                page_nodes.append(node)
            else:
                other_nodes.append(node)

    for bucket in (article_nodes, page_nodes, other_nodes):
        for key in ("datePublished", "dateCreated", "uploadDate"):
            for node in bucket:
                val = node.get(key)
                if val:
                    norm = parse_and_normalize_date(val, max_date=max_date)
                    if norm:
                        return norm

    for raw_text in raw_fallback_texts:
        for m in _JSONLD_PUB_RE.finditer(raw_text):
            norm = parse_and_normalize_date(m.group(1), max_date=max_date)
            if norm:
                return norm

    return ""


def _extract_from_meta(soup: BeautifulSoup, *, max_date: datetime | None = None) -> str:
    by_key: dict[str, list[str]] = {}
    for meta in soup.find_all("meta"):
        content = meta.get("content")
        if not content or not isinstance(content, str):
            continue
        content = content.strip()
        if not content:
            continue
        for attr in ("property", "name", "itemprop", "http-equiv"):
            key = meta.get(attr)
            if key and isinstance(key, str):
                by_key.setdefault(key.strip().lower(), []).append(content)

    for key in _META_DATE_KEYS:
        for val in by_key.get(key, ()):
            norm = parse_and_normalize_date(val, max_date=max_date)
            if norm:
                return norm
    return ""


def _tag_attr_text(tag: Tag) -> str:
    parts: list[str] = []
    cls = tag.get("class")
    if isinstance(cls, list):
        parts.extend(str(c) for c in cls)
    elif isinstance(cls, str):
        parts.append(cls)
    for attr in ("id", "itemprop", "data-testid", "role", "aria-label"):
        v = tag.get(attr)
        if v:
            parts.append(str(v))
    return " ".join(parts)


def _is_in_excluded_section(tag: Tag) -> bool:
    for parent in tag.parents:
        if not isinstance(parent, Tag):
            continue
        if parent.name in _EXCLUDED_ANCESTOR_TAGS:
            return True
        if parent.name in ("body", "html", "[document]"):
            continue
        if _EXCLUDED_ATTR_RE.search(_tag_attr_text(parent)):
            return True
    return False


def _parse_tag_date(tag: Tag, *, allow_month_only: bool = True, max_date: datetime | None = None) -> str:
    for attr in ("datetime", "content", "data-datetime", "data-date", "data-published", "title"):
        val = tag.get(attr)
        if val and isinstance(val, str):
            norm = parse_and_normalize_date(val, allow_month_only=allow_month_only, max_date=max_date)
            if norm:
                return norm
    txt = tag.get_text(" ", strip=True)
    if txt and len(txt) <= 120:
        norm = parse_and_normalize_date(txt, allow_month_only=allow_month_only, max_date=max_date)
        if norm:
            return norm
        norm = extract_text_publish_date(txt, max_chars=120, allow_month_only=allow_month_only, max_date=max_date)
        if norm:
            return norm
    return ""


def _extract_from_time_and_semantic(soup: BeautifulSoup, *, max_date: datetime | None = None) -> str:
    # 1. Explicit itemprop="datePublished" / "dateCreated" on any element
    for prop in ("datePublished", "dateCreated"):
        for tag in soup.find_all(attrs={"itemprop": re.compile(rf"^{prop}$", re.IGNORECASE)}):
            if tag.name == "meta" or _is_in_excluded_section(tag):
                continue
            norm = _parse_tag_date(tag, allow_month_only=True, max_date=max_date)
            if norm:
                return norm

    # 2. <time> elements in 3-pass priority (published-marked -> in article/main/header -> rest of doc)
    pub_times: list[Tag] = []
    primary_times: list[Tag] = []
    other_times: list[Tag] = []

    for tag in soup.find_all("time"):
        if _is_in_excluded_section(tag):
            continue
        attr_text = _tag_attr_text(tag)
        has_pub = bool(tag.has_attr("pubdate") or _PUBLISH_HINT_RE.search(attr_text))
        is_mod = bool(_MODIFIED_HINT_RE.search(attr_text))
        if has_pub:
            pub_times.append(tag)
        elif is_mod:
            continue
        else:
            in_primary = any(
                isinstance(p, Tag) and p.name in ("article", "main", "header") for p in tag.parents
            )
            if in_primary:
                primary_times.append(tag)
            else:
                other_times.append(tag)

    for bucket in (pub_times, primary_times, other_times):
        for tag in bucket:
            norm = _parse_tag_date(tag, allow_month_only=True, max_date=max_date)
            if norm:
                return norm

    return ""


def _extract_from_top_text(soup: BeautifulSoup, *, max_date: datetime | None = None) -> str:
    containers: list[Tag] = []
    for name in ("article", "main"):
        found = soup.find(name)
        if found is not None:
            containers.append(found)
    if soup.body is not None:
        containers.append(soup.body)
    elif not containers:
        containers.append(soup)

    # Pass 4a: Dedicated date/byline/meta elements near the top of primary container(s)
    for container in containers:
        checked = 0
        for tag in container.find_all(["span", "p", "div", "li", "dd", "small"]):
            if checked >= 120:
                break
            checked += 1
            if _is_in_excluded_section(tag):
                continue
            attr_text = _tag_attr_text(tag)
            if not attr_text or not _DATE_CLASS_RE.search(attr_text):
                continue
            if _MODIFIED_HINT_RE.search(attr_text) and not _PUBLISH_HINT_RE.search(attr_text):
                continue
            txt = tag.get_text(" ", strip=True)
            if not txt or len(txt) > 120 or _COPYRIGHT_LINE_RE.search(txt):
                continue
            norm = _parse_tag_date(tag, allow_month_only=True, max_date=max_date)
            if norm:
                return norm

    # Pass 4b: Clean visible text near the top of <article>, then <main>, then <body>
    # Note: we intentionally KEEP <header> because blog titles & dates commonly live inside <header>!
    skip_tags = {"script", "style", "noscript", "svg", "nav", "footer", "aside", "form"}
    for container in containers:
        pieces: list[str] = []
        total_len = 0
        for elem in container.descendants:
            if isinstance(elem, Tag) or not isinstance(elem, str):
                continue
            parent = elem.parent
            if not isinstance(parent, Tag):
                continue
            skip = False
            curr: Tag | None = parent
            while curr is not None and curr is not container:
                if curr.name in skip_tags or _EXCLUDED_ATTR_RE.search(_tag_attr_text(curr)):
                    skip = True
                    break
                curr = curr.parent if isinstance(curr.parent, Tag) else None
            if skip:
                continue
            chunk = " ".join(elem.split())
            if not chunk:
                continue
            pieces.append(chunk)
            total_len += len(chunk) + 1
            if total_len >= 3800:
                break

        top_text = "\n".join(pieces)
        norm = extract_text_publish_date(top_text, max_chars=3500, allow_month_only=False, max_date=max_date)
        if norm:
            return norm

    return ""


def _walk_hydration_json(obj: Any, *, max_date: datetime | None = None, depth: int = 0) -> str:
    if depth > 10:
        return ""
    if isinstance(obj, dict):
        for key in (
            "datePublished",
            "publishedAt",
            "published_at",
            "publishDate",
            "pubDate",
            "publicationDate",
            "dateCreated",
        ):
            val = obj.get(key)
            if isinstance(val, (str, int, float)) and not isinstance(val, bool):
                norm = parse_and_normalize_date(val, max_date=max_date)
                if norm:
                    return norm
        for v in obj.values():
            if isinstance(v, (dict, list)):
                found = _walk_hydration_json(v, max_date=max_date, depth=depth + 1)
                if found:
                    return found
    elif isinstance(obj, list):
        for item in obj[:50]:
            if isinstance(item, (dict, list)):
                found = _walk_hydration_json(item, max_date=max_date, depth=depth + 1)
                if found:
                    return found
    return ""


def _extract_from_hydration_scripts(soup: BeautifulSoup, *, max_date: datetime | None = None) -> str:
    # 1. Next.js __NEXT_DATA__
    next_data = soup.find("script", id="__NEXT_DATA__")
    if next_data:
        raw = (next_data.string or next_data.get_text() or "").strip()
        if raw:
            try:
                found = _walk_hydration_json(json.loads(raw), max_date=max_date)
                if found:
                    return found
            except Exception:
                pass

    # 2. Targeted keys inside Next.js RSC / Nuxt / inline state scripts
    for script in soup.find_all("script"):
        raw = script.string or script.get_text() or ""
        if not raw or len(raw) > 500_000:
            continue
        if not any(
            k in raw
            for k in ("datePublished", "publishedAt", "published_at", "publishDate", "pubDate", "publicationDate")
        ):
            continue
        for m in _HYDRATION_PUB_RE.finditer(raw):
            norm = parse_and_normalize_date(m.group(1), max_date=max_date)
            if norm:
                return norm

    return ""


def extract_html_publish_date(
    html: str,
    url: str = "",
    *,
    max_date: datetime | None = None,
) -> str:
    """Extract true article publication date from raw HTML using a multi-layer cascade.

    Cascade order:
      1. JSON-LD (`datePublished`, `dateCreated`, `uploadDate`)
      2. `<meta>` tags (`article:published_time`, `og:published_time`, `publish_date`, `DC.date.issued`, `sailthru.date`, `date`, ...)
      3. `<time datetime="...">` and `itemprop="datePublished"` semantic elements
      4. Clean visible text date near the top of the page (e.g., `October 31, 2024`, `Apr 22, 2025`, `2025-11-17`, `2025年11月17日`)
      4.5. SPA/Next.js hydration JSON (`__NEXT_DATA__`, RSC payload)
      5. URL path date fallback (`/YYYY/MM/DD/` or `/YYYY-MM-DD-...`)

    Returns strict UTC ISO-8601 `YYYY-MM-DDTHH:MM:SSZ`, or `""` if genuinely unknown.
    NEVER substitutes `datetime.now()`.
    """
    if not html or not html.strip():
        return extract_url_publish_date(url, max_date=max_date) if url else ""

    soup = BeautifulSoup(html, "html.parser")

    # Layer 1: JSON-LD
    res = _extract_from_jsonld(soup, max_date=max_date)
    if res:
        return res

    # Layer 2: <meta> tags
    res = _extract_from_meta(soup, max_date=max_date)
    if res:
        return res

    # Layer 3: <time> & semantic itemprop elements
    res = _extract_from_time_and_semantic(soup, max_date=max_date)
    if res:
        return res

    # Layer 4: Top-of-page visible text (handles Physical Intelligence & custom static/Next.js blogs)
    res = _extract_from_top_text(soup, max_date=max_date)
    if res:
        return res

    # Layer 4.5: Embedded Next.js / SPA hydration state
    res = _extract_from_hydration_scripts(soup, max_date=max_date)
    if res:
        return res

    # Layer 5: URL path date fallback
    if url:
        res = extract_url_publish_date(url, max_date=max_date)
        if res:
            return res

    return ""


def extract_card_publish_date(anchor_tag: Tag, *, link_pattern: str = "") -> str:
    """Safely extract a fallback publication date from a single blog index card around `<a>`.

    Stops walking up parents if a container holds multiple distinct post links, preventing
    cross-post date contamination.
    """
    if not isinstance(anchor_tag, Tag):
        return ""

    # 1. Inside the <a> tag itself
    time_in_a = anchor_tag.find("time")
    if time_in_a is not None:
        norm = _parse_tag_date(time_in_a, allow_month_only=True)
        if norm:
            return norm
    norm = extract_text_publish_date(anchor_tag.get_text(" ", strip=True), max_chars=400)
    if norm:
        return norm

    # 2. Walk up at most 2 ancestor card containers, ONLY while container owns a single article link
    curr = anchor_tag.parent
    for _ in range(2):
        if not isinstance(curr, Tag) or curr.name in ("body", "html", "ul", "ol", "section", "main"):
            break
        hrefs: set[str] = set()
        for a in curr.find_all("a", href=True):
            href = str(a["href"]).strip().split("#")[0].rstrip("/")
            if not href:
                continue
            if link_pattern and link_pattern not in href:
                continue
            hrefs.add(href)
        if len(hrefs) > 1:
            break
        t = curr.find("time")
        if t is not None:
            norm = _parse_tag_date(t, allow_month_only=True)
            if norm:
                return norm
        txt = curr.get_text(" ", strip=True)
        if txt and len(txt) <= 600:
            norm = extract_text_publish_date(txt, max_chars=600)
            if norm:
                return norm
        curr = curr.parent

    return ""
