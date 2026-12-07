"""Bounded SEC EDGAR inputs for U.S. issuer earnings history."""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import time
import zlib
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from threading import BoundedSemaphore, Lock
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy.engine import make_url

from data_provider.us_index_mapping import is_us_index_code

_TICKERS = "https://www.sec.gov/files/company_tickers.json"
_TICKER_SEARCH = "https://efts.sec.gov/LATEST/search-index"
_SUBMISSIONS = "https://data.sec.gov/submissions/"
_FACTS = "https://data.sec.gov/api/xbrl/companyfacts/"
_ARCHIVES = "https://www.sec.gov/Archives/edgar/data/"
_BUNDLED_TICKERS = Path(__file__).with_name("us_filing_tickers.json")
_LOG = logging.getLogger(__name__)
_HEADERS = {
    "User-Agent": "DailyStockAnalysis EDGAR client (https://github.com/ZhuLinsen/daily_stock_analysis)",
    "Accept": "application/json",
    "Accept-Encoding": "identity",
}
_MAX_JSON = 24 * 1024 * 1024
_MAX_CACHE = 128
_MAX_ARCHIVES = 2
_REQUEST_TIMEOUT = 3.0
_TOTAL_TIMEOUT = 9.0
_RATE_SPACING = 0.20
_TTL_TICKERS = 24 * 3600
_TTL_ISSUER = 6 * 3600
_TTL_ARCHIVE = 7 * 24 * 3600
_TTL_FAILURE = 60
_MAX_STALE_AGE = 30 * 24 * 3600
_ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")
_TICKER = re.compile(r"[A-Z]{1,5}(?:[.-][A-Z])?")
_DOCUMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\.(?:html?|txt)", re.IGNORECASE)
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_SEC_ACCEPTED_AT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})",
)
_PERIODIC = frozenset({"10-Q", "10-K", "20-F", "40-F"})
_CURRENT = frozenset({"8-K", "6-K"})
_COLUMNS = ("accessionNumber", "form", "filingDate", "acceptanceDateTime", "reportDate", "primaryDocument", "items")
_REQUEST_SLOTS = BoundedSemaphore(2)
_LOAD_LOCK = Lock()
_RATE_LOCK = Lock()
_LOADING: set[tuple[Path | None, str]] = set()
_NEXT_REQUEST_AT = 0.0


@dataclass(frozen=True)
class _Observation:
    data: dict[str, Any] | None = None
    reason: str | None = None
    observed_at: float | None = None


@dataclass(frozen=True)
class _CachedObservation:
    observation: _Observation
    expires: float
    observed_at: float


def _ticker(value: object) -> str | None:
    if not isinstance(value, str) or not value.isascii():
        return None
    clean = value.strip().upper().removesuffix(".US").replace("-", ".")
    return clean if _TICKER.fullmatch(clean) and not is_us_index_code(clean) else None


def _cik(value: object) -> str | None:
    raw = str(value) if type(value) is int else value
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,10}", raw) or int(raw) == 0:
        return None
    return raw.zfill(10)


def _date(value: object) -> str | None:
    if not isinstance(value, str) or not _DAY.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _acceptance(value: object) -> str | None:
    if not isinstance(value, str) or not _SEC_ACCEPTED_AT.fullmatch(value):
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(timezone.utc).isoformat() if stamp.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _cache_path(db_manager: Any) -> Path | None:
    if db_manager is not None:
        url = make_url(db_manager._db_url)
        if url.get_backend_name() == "sqlite" and url.database in (":memory:", None):
            return None
        location = url.database if url.get_backend_name() == "sqlite" else None
    else:
        location = None
    if not location:
        from src.config import get_config

        location = get_config().database_path
    path = Path(location).expanduser().resolve()
    return path.with_name(f"{path.name}.us-edgar.sqlite3")


def _read_cache(path: Path | None, key: str) -> _CachedObservation | None:
    if path is None or not path.is_file():
        return None
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as connection:
            row = connection.execute(
                "SELECT body, reason, expires_at, saved_at FROM edgar_cache WHERE cache_key = ?", (key,),
            ).fetchone()
        if not row:
            return None
        body, reason, expires, observed_at = row
        if body is None:
            return _CachedObservation(_Observation(reason=reason), expires, observed_at)
        decoder = zlib.decompressobj()
        raw = decoder.decompress(body, _MAX_JSON + 1)
        if not decoder.eof or len(raw) > _MAX_JSON:
            return None
        data = json.loads(raw)
        return _CachedObservation(_Observation(data, reason, observed_at), expires, observed_at) if isinstance(data, dict) else None
    except (OSError, sqlite3.Error, ValueError, zlib.error, RecursionError):
        return None


def _save_cache(path: Path | None, key: str, reply: _Observation, ttl: float, *, observed_at: float | None = None) -> None:
    if path is None:
        return
    if reply.data is None:
        body = None
    else:
        raw = json.dumps(reply.data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        if len(raw) > _MAX_JSON:
            return
        body = zlib.compress(raw, level=3)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=0.3)) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS edgar_cache (cache_key TEXT PRIMARY KEY, expires_at REAL NOT NULL, "
                "saved_at REAL NOT NULL, body BLOB, reason TEXT)",
            )
            stamp = time.time()
            connection.execute(
                "INSERT INTO edgar_cache VALUES(?, ?, ?, ?, ?) ON CONFLICT(cache_key) DO UPDATE SET "
                "expires_at=excluded.expires_at,saved_at=excluded.saved_at,body=excluded.body,reason=excluded.reason",
                (key, stamp + ttl, observed_at if observed_at is not None else stamp, body, reply.reason),
            )
            connection.execute(
                "DELETE FROM edgar_cache WHERE expires_at <= ? AND (body IS NULL OR saved_at <= ?)",
                (stamp, stamp - _MAX_STALE_AGE),
            )
            connection.execute(
                "DELETE FROM edgar_cache WHERE cache_key IN (SELECT cache_key FROM edgar_cache "
                "ORDER BY saved_at DESC, cache_key LIMIT -1 OFFSET ?)", (_MAX_CACHE,),
            )
    except (OSError, sqlite3.Error):
        pass


def _request(
    url: str, deadline: float, *, max_bytes: int, params: dict[str, str] | None = None,
    parser: Callable[[bytes], dict | None] | None = None,
) -> _Observation:
    """Fetch only caller-selected SEC hosts, with no redirects or response-derived paths."""
    global _NEXT_REQUEST_AT
    if not _REQUEST_SLOTS.acquire(blocking=False):
        return _Observation(reason="provider_pending")
    try:
        with _RATE_LOCK:
            now = time.monotonic()
            starts_at = max(now, _NEXT_REQUEST_AT)
            if starts_at >= deadline:
                return _Observation(reason="provider_pending")
            _NEXT_REQUEST_AT = starts_at + _RATE_SPACING
        if starts_at > now:
            time.sleep(starts_at - now)
        remaining = min(_REQUEST_TIMEOUT, deadline - time.monotonic())
        if remaining <= 0:
            return _Observation(reason="provider_pending")
        headers = _HEADERS
        agent = os.getenv("DSA_SEC_USER_AGENT", "").strip()
        if 0 < len(agent) <= 180 and agent.isascii() and agent.isprintable():
            headers = {**headers, "User-Agent": agent}
        if parser is not None:
            headers = {**headers, "Accept": "text/html, application/xhtml+xml"}
        with httpx.stream("GET", url, params=params, headers=headers, timeout=remaining, follow_redirects=False) as response:
            if response.status_code in (429, 503):
                retry = response.headers.get("Retry-After", "")
                cooldown = min(int(retry), 120) if retry.isascii() and retry.isdigit() and len(retry) <= 4 else 30
                with _RATE_LOCK:
                    _NEXT_REQUEST_AT = max(_NEXT_REQUEST_AT, time.monotonic() + max(cooldown, 1))
            if response.status_code != 200:
                _LOG.info("SEC EDGAR request unavailable host=%s status=%s", urlsplit(url).hostname, response.status_code)
                return _Observation(reason="not_found" if response.status_code == 404 else "provider_unavailable")
            if length := response.headers.get("Content-Length"):
                if length.isascii() and length.isdigit() and (len(length) > 12 or int(length) > max_bytes):
                    return _Observation(reason="provider_payload_invalid")
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=65_536):
                if len(body) + len(chunk) > max_bytes or time.monotonic() >= deadline:
                    return _Observation(reason="provider_payload_invalid")
                body.extend(chunk)
        document = parser(bytes(body)) if parser is not None else json.loads(body, parse_constant=lambda value: None)
        return _Observation(document) if isinstance(document, dict) else _Observation(reason="provider_payload_invalid")
    except (httpx.HTTPError, OSError, ValueError, RecursionError) as error:
        _LOG.info("SEC EDGAR request failed host=%s error=%s", urlsplit(url).hostname, type(error).__name__)
        return _Observation(reason="provider_unavailable")
    finally:
        _REQUEST_SLOTS.release()


def _cached(path: Path | None, key: str, ttl: int, loader: Callable[[], _Observation]) -> _Observation:
    if (found := _read_cache(path, key)) is not None and found.expires > time.time():
        return found.observation
    identity = path, key
    with _LOAD_LOCK:
        previous = _read_cache(path, key)
        stamp = time.time()
        if previous is not None and previous.expires > stamp:
            return previous.observation
        fallback = None
        if previous is not None and previous.observation.data is not None and previous.observed_at + _MAX_STALE_AGE > stamp:
            fallback = _Observation(previous.observation.data, "stale_source", previous.observed_at)
        if identity in _LOADING:
            return fallback or _Observation(reason="provider_pending")
        _LOADING.add(identity)
    try:
        result = loader()
        if result.data is None and fallback is not None:
            if result.reason != "provider_pending":
                grace_left = previous.observed_at + _MAX_STALE_AGE - time.time()
                if grace_left > 0:
                    _save_cache(path, key, fallback, min(_TTL_FAILURE, grace_left), observed_at=previous.observed_at)
                    return fallback
            else:
                return fallback
        if result.reason != "provider_pending":
            if result.data is not None:
                result = replace(result, observed_at=time.time())
            _save_cache(path, key, result, ttl if result.data is not None else _TTL_FAILURE, observed_at=result.observed_at)
        return result
    finally:
        with _LOAD_LOCK:
            _LOADING.discard(identity)


def _ticker_map(deadline: float) -> _Observation:
    reply = _request(_TICKERS, deadline, max_bytes=3 * 1024 * 1024)
    if reply.data is None:
        return reply
    symbols: dict[str, set[str]] = {}
    for row in reply.data.values():
        if isinstance(row, dict) and (symbol := _ticker(row.get("ticker"))) and (cik := _cik(row.get("cik_str"))):
            symbols.setdefault(symbol, set()).add(cik)
    if not symbols:
        return _Observation(reason="provider_payload_invalid")
    return _Observation({symbol: next(iter(ciks)) if len(ciks) == 1 else None for symbol, ciks in symbols.items()})


def _search_ticker(symbol: str, deadline: float) -> _Observation:
    reply = _request(_TICKER_SEARCH, deadline, max_bytes=128 * 1024, params={"keysTyped": symbol.replace(".", "-")})
    if reply.data is None:
        return reply
    matches = set()
    hits = reply.data.get("hits", {})
    rows = hits.get("hits") if isinstance(hits, dict) else None
    if not isinstance(rows, list) or reply.data.get("timed_out") is True:
        return _Observation(reason="provider_payload_invalid")
    for row in rows:
        detail = row.get("_source") if isinstance(row, dict) else None
        tickers = detail.get("tickers") if isinstance(detail, dict) else None
        if isinstance(tickers, str) and symbol in map(_ticker, tickers.split(",")) and (cik := _cik(row.get("_id"))):
            matches.add(cik)
    if len(matches) != 1:
        return _Observation(reason="symbol_not_found" if not matches else "issuer_mismatch")
    return _Observation({"cik": matches.pop()})


@lru_cache(maxsize=1)
def _bundled_ticker_map() -> dict[str, str]:
    try:
        if _BUNDLED_TICKERS.stat().st_size > 1_000_000:
            return {}
        payload = json.loads(_BUNDLED_TICKERS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict) or payload.get("source") != _TICKERS or not isinstance(payload.get("tickers"), dict):
        return {}
    return {ticker: cik for ticker, cik in payload["tickers"].items() if _ticker(ticker) == ticker and _cik(cik) == cik}


def _resolve_cik(path: Path | None, symbol: str, deadline: float) -> _Observation:
    retained = _read_cache(path, f"verified-ticker:{symbol}")
    if retained is not None and retained.expires > time.time() and retained.observation.data is not None:
        return retained.observation
    table = _cached(path, "ticker-map", _TTL_TICKERS, lambda: _ticker_map(deadline))
    if table.data is not None:
        if cik := _cik(table.data.get(symbol)):
            return _Observation({"cik": cik}, table.reason)
        if table.reason != "stale_source":
            return _Observation(reason="issuer_mismatch" if symbol in table.data else "symbol_not_found")
    # The SEC's public issuer autocomplete is a different official endpoint.
    # Match the ticker itself, never a company-name or prefix guess.
    search = table if table.reason == "provider_pending" else _cached(
        path, f"ticker:{symbol}", _TTL_TICKERS, lambda: _search_ticker(symbol, deadline),
    )
    if search.data is not None or search.reason in ("symbol_not_found", "issuer_mismatch"):
        return search
    if cik := _bundled_ticker_map().get(symbol):
        return _Observation({"cik": cik, "bundled": True})
    return search if search.reason == "provider_pending" else _Observation(reason="ticker_unavailable")


def _filings(columns: object, cik: str) -> list[dict]:
    if not isinstance(columns, Mapping):
        return []
    arrays = {key: value if isinstance(value := columns.get(key), list) else [] for key in _COLUMNS}
    row_count = len(arrays["accessionNumber"])
    if any(len(arrays[key]) != row_count for key in ("form", "filingDate", "primaryDocument")):
        return []
    for key in ("acceptanceDateTime", "reportDate", "items"):
        if len(arrays[key]) != row_count:
            arrays[key] = []
    rows = []
    for index, accession in enumerate(arrays["accessionNumber"][:5_000]):
        fields = {key: array[index] if index < len(array) else None for key, array in arrays.items()}
        form = fields["form"]
        if (
            not isinstance(accession, str) or not _ACCESSION.fullmatch(accession)
            or not isinstance(form, str) or form.removesuffix("/A") not in _PERIODIC | _CURRENT
            or not (filed := _date(fields["filingDate"]))
        ):
            continue
        primary = fields["primaryDocument"]
        if not isinstance(primary, str) or not _DOCUMENT.fullmatch(primary) or ".." in primary:
            continue
        items = fields["items"]
        rows.append({
            "accession": accession, "form": form, "filed": filed,
            "accepted_at": _acceptance(fields["acceptanceDateTime"]), "report_date": _date(fields["reportDate"]),
            "primary_document": primary, "url": f"{_ARCHIVES}{int(cik)}/{accession.replace('-', '')}/{primary}",
            "items": items.strip() if isinstance(items, str) and len(items) <= 240 else None,
        })
    return rows


def _archive_names(meta: object, cik: str) -> list[str]:
    if not isinstance(meta, list):
        return []
    allowed = re.compile(rf"CIK{cik}-submissions-[0-9]{{3,5}}\.json")
    choices = {}
    for entry in meta[:100]:
        if isinstance(entry, dict) and (name := entry.get("name")) and isinstance(name, str) and allowed.fullmatch(name):
            choices[name] = _date(entry.get("filingTo")) or ""
    return sorted(choices, key=lambda name: (choices[name], name), reverse=True)


def _data_for_cik(url: str, deadline: float, cik: str, *, max_bytes: int, required: str) -> _Observation:
    reply = _request(url, deadline, max_bytes=max_bytes)
    if reply.data is not None:
        received_cik = _cik(reply.data.get("cik"))
        if received_cik is not None and received_cik != cik:
            return _Observation(reason="issuer_mismatch")
        if received_cik is None or not isinstance(reply.data.get(required), dict):
            _LOG.info("SEC EDGAR response missing required issuer fields artifact=%s", required)
            return _Observation(reason="provider_payload_invalid")
    return reply


def get_filing_source(symbol: str, *, db_manager: Any = None, now: datetime | None = None) -> dict[str, Any]:
    """Return official CompanyFacts and accepted submission evidence for one exact US ticker."""
    code = _ticker(symbol)
    result = {"symbol": code or symbol, "cik": None, "source": "sec_edgar", "source_fetched_at": None,
              "source_quality": "unavailable", "status": "unavailable",
              "reason": "unsupported_asset", "facts": {}, "filings": [], "archive_limited": False}
    if code is None:
        return result
    stamp = now or datetime.now(timezone.utc)
    if stamp.utcoffset() is None:
        return {**result, "reason": "invalid_observation_time"}
    deadline = time.monotonic() + _TOTAL_TIMEOUT
    path = _cache_path(db_manager)
    resolved = _resolve_cik(path, code, deadline)
    if resolved.data is None:
        return {**result, "reason": resolved.reason}
    cik = resolved.data["cik"]
    result["cik"] = cik
    bundled = resolved.data.get("bundled") is True
    key = f"CIK{cik}.json"
    submissions = _cached(path, f"submissions:{cik}", _TTL_ISSUER, lambda: _data_for_cik(
        _SUBMISSIONS + key, deadline, cik, max_bytes=4 * 1024 * 1024, required="filings",
    ))
    if submissions.reason == "issuer_mismatch":
        return {**result, "reason": "issuer_mismatch"}
    sub = submissions.data or {}
    tickers = sub.get("tickers")
    if isinstance(tickers, list) and tickers and code not in map(_ticker, tickers):
        _LOG.info("SEC EDGAR issuer check refused a mismatched ticker bundled=%s", bundled)
        return {**result, "reason": "issuer_mismatch"}
    if bundled:
        if not isinstance(tickers, list) or code not in map(_ticker, tickers):
            return {**result, "reason": "provider_pending" if submissions.reason == "provider_pending" else "filings_unavailable"}
        if resolved.data.get("confirmed") is not True and submissions.reason != "stale_source":
            _save_cache(path, f"verified-ticker:{code}", _Observation({"cik": cik, "bundled": True, "confirmed": True}), _TTL_ISSUER)
            _LOG.info("SEC EDGAR confirmed a bundled ticker against official submissions")
    filings_data = sub.get("filings", {})
    recent = _filings(filings_data.get("recent"), cik)
    kinds = filings_data.get("recent", {}).get("form", []) if isinstance(filings_data.get("recent"), dict) else []
    if isinstance(kinds, list) and any(form in ("N-CSR", "N-CEN", "NPORT-P") for form in kinds) and not recent:
        return result  # A fund disclosure is not issuer earnings.
    facts = _cached(path, f"facts:{cik}", _TTL_ISSUER, lambda: _data_for_cik(
        _FACTS + key, deadline, cik, max_bytes=_MAX_JSON, required="facts",
    ))
    names = _archive_names(filings_data.get("files"), cik)
    result["archive_limited"] = len(names) > _MAX_ARCHIVES
    archive_problem = False
    stale = "stale_source" in (resolved.reason, submissions.reason, facts.reason)
    rows = {row["accession"]: row for row in recent}
    for name in names[:_MAX_ARCHIVES]:
        archive = _cached(path, f"archive:{name}", _TTL_ARCHIVE, lambda: _request(
            _SUBMISSIONS + name, deadline, max_bytes=6 * 1024 * 1024,
        ))
        if archive.data is None:
            archive_problem = True
        else:
            stale = stale or archive.reason == "stale_source"
            for row in _filings(archive.data, cik):
                rows.setdefault(row["accession"], row)
    instant = stamp.astimezone(timezone.utc)
    filings = sorted((row for row in rows.values() if (datetime.fromisoformat(accepted) <= instant
                      if (accepted := row["accepted_at"]) else row["filed"] <= instant.date().isoformat())),
                     key=lambda row: (row["filed"], row["accepted_at"] or "", row["accession"]), reverse=True)
    facts_data = facts.data if facts.data is not None and facts.data.get("facts") else {}
    result.update(facts=facts_data, filings=filings)
    observed = facts.observed_at if facts_data else submissions.observed_at if filings else None
    if observed is not None:
        result["source_fetched_at"] = datetime.fromtimestamp(observed, timezone.utc).isoformat()
    pending = "provider_pending" in (submissions.reason, facts.reason)
    if not filings and not facts_data:
        return {**result, "reason": "provider_pending" if pending else "filings_unavailable"}
    reason = "provider_pending" if pending else "filings_unavailable" if not filings else (
        "facts_unavailable" if not facts_data else "archive_incomplete" if archive_problem else "stale_source" if stale else None
    )
    return {**result, "status": "partial" if reason else "available", "source_quality": "stale" if stale else "fresh", "reason": reason}
