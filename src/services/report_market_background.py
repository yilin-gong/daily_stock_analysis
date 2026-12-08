"""Bounded, source-linked market context from an existing report archive."""

from datetime import date, datetime, timedelta
import re
from urllib.parse import urlsplit

from src.core.trading_calendar import get_next_trading_date, get_trading_session_close
from src.services.market_review_history import (
    _field,
    _list,
    _mapping,
    _region,
    _row_session,
    _session,
    _snapshot_session,
    summarize_market_review_archive,
)
from src.services.report_news_evidence import normalize_report_news_url, public_report_news_url
from src.utils.market_review_region import MARKET_REVIEW_REGION_SET

_MAX_INDEX_ROWS = 8
_MAX_SECTOR_ROWS = 11
_MAX_ARTICLES = 4
_POST_CLOSE_COVERAGE = timedelta(hours=4)
_BROAD_MARKET = re.compile(
    r"\b(?:Wall Street|U\.?S\.? (?:stocks|equities)|S&P 500|Nasdaq Composite|Dow Jones|Federal Reserve|"
    r"the Fed|Treasury yields?|inflation|nonfarm payrolls?)\b|美股|标普500|纳斯达克综合|美联储|美债收益率|非农",
    re.IGNORECASE,
)


def _market_payload(payload, region):
    if payload.get("kind", "market_review") != "market_review":
        return None
    markets = payload.get("markets")
    if isinstance(markets, (dict, list)):
        entries = markets.items() if isinstance(markets, dict) else ((None, child) for child in markets)
        matches = []
        for key, child in entries:
            child = _mapping(child)
            key_region, child_region = _region(key), _region(child.get("region"))
            if child and (child_region or key_region) == region and key_region in (None, region):
                matches.append(child)
        if len(matches) != 1:
            return None
        child = matches[0]
        if child.get("kind", "market_review") != "market_review":
            return None
        return {**child, "region": region, "language": child.get("language") or payload.get("language")}
    declared = _region(payload.get("region"))
    return {**payload, "region": region} if declared == region else None


def _aware(raw):
    try:
        stamp = datetime.fromisoformat(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return stamp if stamp.utcoffset() is not None else None


def _review_window(day, previous):
    if not day or not previous:
        return None
    session, prior = date.fromisoformat(day), date.fromisoformat(previous)
    if get_next_trading_date("us", prior) != session:
        return None
    close = get_trading_session_close("us", session)
    before = get_trading_session_close("us", prior)
    if close is None or before is None:
        return None
    return before, close + _POST_CLOSE_COVERAGE


def _catalyst(row, symbol, session, window, publishers):
    row_day = _field(row, "session_date", "sessionDate")
    if row_day is not None and _session(row_day) != session:
        return None
    relationship = row.get("relationship")
    title = row.get("title")
    if relationship not in ("reported_explanation", "context") or not isinstance(title, str) or not title.strip():
        return None
    url = public_report_news_url(row.get("url"))
    parsed = urlsplit(url)
    publisher = publishers.get((parsed.hostname or "").lower().removeprefix("www."))
    published = _aware(_field(row, "published_at", "publishedAt"))
    raw_updated = _field(row, "updated_at", "updatedAt")
    updated = _aware(raw_updated) if raw_updated is not None else published
    previous_close, cutoff = window
    if parsed.scheme != "https" or parsed.path in ("", "/") or not publisher or published is None or updated is None:
        return None
    if not previous_close < published <= updated <= cutoff:
        return None
    summary = row.get("summary")
    excerpt = " ".join(summary.split())[:280] if isinstance(summary, str) else ""
    return {"symbol": symbol, "title": " ".join(title.split())[:280], "publisher": publisher,
            "url": url, "published_at": published.isoformat(), "relationship": relationship, "session_date": session,
            **({"summary": excerpt} if excerpt else {}),
            **({"updated_at": updated.isoformat()} if raw_updated is not None else {})}


def _us_catalysts(payload, sectors):
    from src.services.us_sector_news import _VERIFIED_PUBLISHERS
    from src.services.us_sector_snapshot import _SYMBOLS

    snapshot = _mapping(_field(payload, "us_sector_snapshot", "usSectorSnapshot"))
    review = _mapping(_field(payload, "us_sector_review", "usSectorReview"))
    snapshot_day = _snapshot_session(snapshot)
    review_day = _row_session(review)
    session = snapshot_day or review_day
    if session is None:
        return []
    # When both artifacts exist on the same trading day, keep the verified
    # close window and accept only coverage attached to that session.
    archive = snapshot if snapshot_day else review
    previous = _session(_field(archive, "previous_session_date", "previousSessionDate"))
    if not previous and review_day == session:
        previous = _session(_field(review, "previous_session_date", "previousSessionDate"))
    if not (window := _review_window(session, previous)):
        return []

    rows = []
    if review_day == session:
        rows.extend((row.get("symbol"), row) for row in map(_mapping, _list(review.get("catalysts"))))
    priced_symbols = {row.get("code") for row in sectors if row.get("session_date") == session}
    if snapshot_day:
        for sector in map(_mapping, _list(snapshot.get("sectors"))):
            symbol = sector.get("symbol")
            if isinstance(symbol, str) and symbol in priced_symbols:
                rows.extend((symbol, row) for row in map(_mapping, _list(_field(sector, "news_evidence", "newsEvidence"))))

    moves = []
    for symbol, row in rows:
        if symbol in _SYMBOLS and (not snapshot_day or symbol in priced_symbols):
            if item := _catalyst(row, symbol, session, window, _VERIFIED_PUBLISHERS):
                moves.append(item)
    for article in map(_mapping, _list(payload.get("news"))):
        title = article.get("title")
        if not isinstance(title, str) or not _BROAD_MARKET.search(title):
            continue
        published_at = _field(article, "publisher_published_at", "publisherPublishedAt")
        context = {**article, "relationship": "context", "published_at": published_at}
        if item := _catalyst(context, None, session, window, _VERIFIED_PUBLISHERS):
            moves.append(item)
    moves.sort(key=lambda item: (item["relationship"] == "reported_explanation", _aware(item["published_at"])), reverse=True)
    unique = {}
    for item in moves:
        unique.setdefault(normalize_report_news_url(item["url"]), item)
    return list(unique.values())[:_MAX_ARTICLES]


def extract_market_background(payload: dict, region: str = "us") -> dict | None:
    """Extract one market's existing moves and dated publisher evidence without fetching."""
    region = _region(region)
    if region not in MARKET_REVIEW_REGION_SET or not isinstance(payload, dict) or not payload:
        return None
    scoped = _market_payload(payload, region)
    if scoped is None:
        return None
    saved = summarize_market_review_archive({"market_review_payload": scoped}) or {}
    indices, sectors = saved.get("indices", [])[:_MAX_INDEX_ROWS], saved.get("sectors", [])[:_MAX_SECTOR_ROWS]
    catalysts = _us_catalysts(scoped, sectors) if region == "us" else []
    if not indices and not sectors and not catalysts:
        return None
    result = {"region": region, "indices": indices, "sectors": sectors, "catalysts": catalysts}
    dates = {row["session_date"] for row in (*indices, *sectors, *catalysts) if "session_date" in row}
    if len(dates) == 1:
        result["session_date"] = dates.pop()
    elif not dates and saved.get("session_date"):
        result["session_date"] = saved["session_date"]
    return result
