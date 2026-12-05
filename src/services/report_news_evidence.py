"""Expose local news evidence stored with the selected DSA analysis report."""

import json
import re
from collections.abc import Callable, Generator, Iterator
from datetime import date, datetime
from ipaddress import ip_address
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo


CODEX_NEWS_SECTION = "Codex 网页新闻"
FINNHUB_NEWS_SECTION = "Finnhub 个股新闻"
YAHOO_RSS_NEWS_SECTION = "Yahoo Finance 个股 RSS"
_HEADER = re.compile(
    rf"## (?P<section>本地资讯证据池|{CODEX_NEWS_SECTION}|{FINNHUB_NEWS_SECTION}|{YAHOO_RSS_NEWS_SECTION})"
    rf"（.+/(?P<code>[^/]+)）"
)
_TRACKING_PARAMS = {"fbclid", "gclid", "mc_cid", "mc_eid"}
_ROW = re.compile(r"([1-9][0-9]*)\. (.+)")
_PUBLISHED_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ].+)?")
_SUMMARY_PREFIX = "   摘要："
_URL_PREFIX = "   来源："
_VERIFICATION_PREFIX = "   核验："
LINK_ONLY = "link_only"
_EASTERN = ZoneInfo("America/New_York")
SOURCE_METADATA = "source_metadata"
_MAX_URL_LENGTH = 2048
_MAX_TITLE_LENGTH = 300
_MAX_SNIPPET_LENGTH = 200


def _web_url(value: str | None) -> str:
    if not isinstance(value, str):
        return ""
    url = value.strip()
    if len(url) > _MAX_URL_LENGTH or "\\" in url:
        return ""
    if any(character.isspace() or ord(character) < 32 or ord(character) == 127 for character in url):
        return ""
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
            return ""
        if parsed.port == 0:
            return ""
    except ValueError:
        return ""
    return url


def public_report_news_url(value: object) -> str:
    """Accept a publisher link with a public domain and a standard HTTP port."""
    if not isinstance(value, str) or not (url := _web_url(value)):
        return ""
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        "." not in host or host.endswith((".local", ".localhost", ".internal", ".test", ".invalid"))
        or parsed.port not in (None, 443 if parsed.scheme == "https" else 80)
        or not re.fullmatch(r"[a-z0-9.-]+", host)
    ):
        return ""
    try:
        ip_address(host)
    except ValueError:
        return "" if host.replace(".", "").isdigit() else url
    return ""


def normalize_report_news_url(url: str) -> tuple:
    """Match repeated coverage while keeping the original clickable source URL."""
    parsed = urlsplit(url)
    try:
        pairs = parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=64)
        identity_query = tuple(sorted(
            (key, value) for key, value in pairs
            if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_PARAMS
        ))
    except ValueError:
        identity_query = parsed.query
    host = parsed.netloc.lower()
    if parsed.port == (443 if parsed.scheme == "https" else 80):
        host = host.rsplit(":", 1)[0]
    return host, parsed.path.rstrip("/") or "/", identity_query


def _filter_section_rows(section: str, keep_row: Callable[[list[str]], bool]) -> str | None:
    lines = section.splitlines()
    starts = [index for index, line in enumerate(lines) if _ROW.fullmatch(line)]
    if not lines or not starts or not _HEADER.fullmatch(lines[0]):
        return section
    kept = lines[:starts[0]]
    number = 0
    for start, stop in zip(starts, [*starts[1:], len(lines)]):
        row = lines[start:stop]
        if keep_row(row):
            number += 1
            kept.extend([f"{number}. {row[0].split('. ', 1)[1]}", *row[1:]])
    return "\n".join(kept) if number else None


def report_news_context_for_analysis(content: str | None) -> str | None:
    """Keep opened-only links on the report page, outside the model's evidence."""
    if not content:
        return content
    sections = [
        _filter_section_rows(section, lambda row: f"{_VERIFICATION_PREFIX}{LINK_ONLY}" not in row)
        for section in re.split(r"\n[ \t]*\n", content)
    ]
    return "\n\n".join(section.strip() for section in sections if section and section.strip()) or None


def combine_report_news_context(*sources: tuple[str | None, str]) -> tuple[str | None, list[str]]:
    """Combine formatted supplemental sources, keeping the first linked copy."""
    seen = set()
    sections = []
    labels = []

    def keep_first_link(row: list[str]) -> bool:
        url = next((_web_url(line.removeprefix(_URL_PREFIX))
                    for line in row if line.startswith(_URL_PREFIX)), "")
        if not url:
            return True
        key = normalize_report_news_url(url)
        if key in seen:
            return False
        seen.add(key)
        return True

    for content, label in sources:
        if not content or not content.strip():
            continue
        content = _filter_section_rows(content, keep_first_link)
        if not content:
            continue
        sections.append(content)
        if report_news_context_for_analysis(content):
            labels.append(label)
    return ("\n\n".join(sections) if sections else None), labels


def report_news_published_at(value: object) -> str:
    """Retain the source's precision and offset, rather than inventing midnight."""
    if isinstance(value, datetime):
        return value.isoformat() if value.utcoffset() is not None else value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str) or not _PUBLISHED_DATE.fullmatch(value):
        return ""
    try:
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()
        stamp = datetime.fromisoformat(value)
        return stamp.isoformat() if stamp.utcoffset() is not None else stamp.date().isoformat()
    except ValueError:
        return ""


def _saved_evidence(news_content: str | None, code: str) -> Iterator[dict[str, str]]:
    if not isinstance(news_content, str):
        return

    lines = iter(news_content.splitlines())
    line = next(lines, None)
    while line is not None:
        header = _HEADER.fullmatch(line)
        if header and header["code"].casefold() == code.casefold():
            line = yield from _saved_section(lines, header["section"])
        else:
            line = next(lines, None)


def _saved_section(lines: Iterator[str], section: str) -> Generator[dict[str, str], None, str | None]:
    line = next(lines, None)
    expected = 1
    while line is not None and (match := _ROW.fullmatch(line)):
        if match.group(1) != str(expected):
            break
        expected += 1
        title = match.group(2).strip()
        summary = ""
        url = ""
        line = next(lines, None)
        if line is not None and line.startswith(_SUMMARY_PREFIX):
            summary = line.removeprefix(_SUMMARY_PREFIX).strip()
            line = next(lines, None)
        if line is not None and line.startswith(_URL_PREFIX):
            url = _web_url(line.removeprefix(_URL_PREFIX))
            line = next(lines, None)

        verification = None
        if line is not None and line.startswith(_VERIFICATION_PREFIX):
            verification = line.removeprefix(_VERIFICATION_PREFIX).strip()
            line = next(lines, None)
        source = ""
        published = ""
        title_without_meta, marker, metadata = title.rpartition("（")
        if marker and title_without_meta.strip() and metadata.endswith("）"):
            title = title_without_meta.strip()
            source = metadata[:-1]
            source_without_date, separator, published_value = source.rpartition(" / ")
            published = report_news_published_at(published_value) if separator else ""
            if published:
                source = source_without_date
        channel = {
            FINNHUB_NEWS_SECTION: "Finnhub",
            CODEX_NEWS_SECTION: "Codex Web",
            "本地资讯证据池": "Local intelligence",
            YAHOO_RSS_NEWS_SECTION: "Yahoo Finance RSS",
        }[section]
        if section == CODEX_NEWS_SECTION and verification != SOURCE_METADATA:
            # Historical Codex rows also predate explicit publisher corroboration.
            verification = LINK_ONLY
            published = ""
        publisher = source.strip()
        if section != "本地资讯证据池":
            publisher = publisher.removeprefix(f"{channel} · ")
        legacy_date = published
        if section == FINNHUB_NEWS_SECTION and len(published) > 10:
            legacy_date = datetime.fromisoformat(published).astimezone(_EASTERN).strftime("%Y-%m-%d %H:%M %Z")
        attribution = " · ".join(part for part in (source.strip(), legacy_date) if part)
        snippet = " — ".join(part for part in (attribution, summary) if part)
        if len(snippet) > _MAX_SNIPPET_LENGTH:
            snippet = snippet[:_MAX_SNIPPET_LENGTH - 1].rstrip() + "…"
        item = {
            "title": title[:_MAX_TITLE_LENGTH], "snippet": snippet, "summary": summary[:_MAX_SNIPPET_LENGTH],
            "url": url, "publisher": publisher, "published_at": published, "source_channel": channel,
        }
        if verification in {LINK_ONLY, SOURCE_METADATA}:
            item["verification"] = verification
        yield item
    return line


def stored_report_news_sources(content: str | None, code: str) -> list[dict[str, str]]:
    """Read the saved publisher metadata used to corroborate supplementary links."""
    return list(_saved_evidence(content, code))


def _local_report_news(record) -> list[dict[str, str]]:
    code = getattr(record, "code", None)
    if not isinstance(code, str) or not code:
        return []

    local = list(_saved_evidence(getattr(record, "news_content", None), code))
    if local:
        return local

    # Agent runs in v3.35 can save their input in the report's context snapshot.
    snapshot_text = getattr(record, "context_snapshot", None)
    if not isinstance(snapshot_text, str):
        return []
    try:
        snapshot = json.loads(snapshot_text)
    except (ValueError, RecursionError):
        return []
    if not isinstance(snapshot, dict):
        return []
    return list(_saved_evidence(
        snapshot.get("news_retrieval_content") or snapshot.get("news_content"), code
    ))


def merge_report_news(record, original: list[dict[str, str]], limit: int) -> list[dict[str, str]]:
    if limit < 1:
        return []

    existing = [{**item, "url": _web_url(item.get("url"))} for item in original]
    if getattr(record, "report_type", None) == "market_review":
        return existing[:limit]
    local = _local_report_news(record)
    if not local:
        return existing[:limit]

    items = []
    seen = set()
    for item in (*local, *existing):
        if url := item["url"]:
            key = normalize_report_news_url(url)
        else:
            key = (item.get("title", "").casefold(), item.get("snippet", ""))
        if key in seen:
            continue
        seen.add(key)
        items.append(item)
        if len(items) >= limit:
            break
    return items
