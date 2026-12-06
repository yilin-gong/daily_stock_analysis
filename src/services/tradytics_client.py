"""Bounded, read-only Tradytics transport with one durable application quota."""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import time
import zlib
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

import httpx

from src.services.us_filing_source import _cache_path
from src.services.us_quarterly_earnings import _instant

_ORIGIN = "https://tradytics.com/api/public/v1"
_MINUTE_LIMIT = 4
_DAY_LIMIT = 40
_MAX_BODY = 256 * 1024
_MAX_EDITIONS = 512
_RETAIN = 7 * 86400
_HTTP_TIMEOUT = 3.0
_LEASE = 15.0
_FAILURE_COOLDOWN = 60.0
_SYMBOL = re.compile(r"[A-Z0-9]{1,10}(?:[.-][A-Z0-9]{1,4})?")
_KEY = re.compile(r"[A-Za-z0-9_.-]{1,256}")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_POLICIES = {
    "/options/flow/timeline": (6 * 3600, {"interval", "from", "to"}),
    "/options/exposure": (6 * 3600, {"greek", "by", "date", "limit"}),
    "/darkpool/levels": (6 * 3600, {"date", "window", "limit"}),
    "/fundamentals/earnings": (12 * 3600, {"limit"}),
    "/fundamentals/estimates": (6 * 3600, {"period"}),
}
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS tradytics_attempt (started REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS tradytics_query (cache_key TEXT PRIMARY KEY, token TEXT, lease REAL NOT NULL, "
    "retry_at REAL NOT NULL, status TEXT, reason TEXT, updated REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS tradytics_reply (id INTEGER PRIMARY KEY, cache_key TEXT NOT NULL, "
    "observed REAL NOT NULL, provider_time TEXT, body BLOB NOT NULL)",
    "CREATE INDEX IF NOT EXISTS tradytics_reply_query_time ON tradytics_reply(cache_key, observed)",
    "CREATE TABLE IF NOT EXISTS tradytics_pause (id INTEGER PRIMARY KEY CHECK(id = 1), retry_at REAL NOT NULL)",
)


@dataclass(frozen=True)
class TradyticsObservation:
    data: dict | None = None
    status: str = "provider"
    reason: str | None = None
    observed_at: datetime | None = None
    as_of: datetime | None = None
    pending: bool = False


@dataclass(frozen=True)
class _Admission:
    lease_token: str | None = None
    status: str = "provider"
    reason: str | None = None
    pending: bool = False


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _api_key(config) -> str | None:
    key = getattr(config, "tradytics_api_key", None) if config is not None else os.getenv("TRADYTICS_API_KEY")
    if callable(getattr(key, "get_secret_value", None)):
        key = key.get_secret_value()
    if isinstance(key, str) and _KEY.fullmatch(key):
        return key
    return None


def tradytics_configured(config=None) -> bool:
    return _api_key(config) is not None


def _path(db_manager) -> Path | None:
    try:
        path = _cache_path(db_manager)
    except (AttributeError, TypeError, ValueError):
        return None
    return path.with_name(path.name.removesuffix(".us-edgar.sqlite3") + ".tradytics.sqlite3") if path else None


def _day(value) -> bool:
    if not isinstance(value, str) or not _DAY.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _count(value, minimum, maximum) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _normalized(endpoint: str, params: Mapping) -> dict | None:
    if not isinstance(endpoint, str) or endpoint not in _POLICIES or not isinstance(params, Mapping):
        return None
    if params.keys() != _POLICIES[endpoint][1] | {"symbol"}:
        return None
    symbol = params["symbol"]
    if not isinstance(symbol, str) or not _SYMBOL.fullmatch(symbol):
        return None
    if endpoint == "/options/flow/timeline":
        valid = params["interval"] == "1d" and _day(params["from"]) and params["from"] == params["to"]
    elif endpoint == "/options/exposure":
        valid = params["greek"] == "gamma" and params["by"] == "strike" and _day(params["date"]) and _count(params["limit"], 1, 5)
    elif endpoint == "/darkpool/levels":
        valid = _day(params["date"]) and _count(params["window"], 1, 20) and _count(params["limit"], 1, 12)
    elif endpoint == "/fundamentals/earnings":
        valid = _count(params["limit"], 1, 24)
    else:
        valid = params["period"] == "quarter"
    return dict(params) if valid else None


def _read(path: Path | None, key: str, cutoff: datetime, ttl: int) -> TradyticsObservation | None:
    if path is None or not path.is_file():
        return None
    stamp = cutoff.timestamp()
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as connection:
            entry = connection.execute(
                "SELECT observed, provider_time, body FROM tradytics_reply WHERE cache_key=? AND observed BETWEEN ? AND ? "
                "ORDER BY observed DESC, id DESC LIMIT 1", (key, stamp - _RETAIN, stamp),
            ).fetchone()
        if entry is None:
            return None
        saved, value_time, payload = entry
        decoder = zlib.decompressobj()
        body = decoder.decompress(payload, _MAX_BODY + 1)
        if not decoder.eof or len(body) > _MAX_BODY:
            return None
        data = json.loads(body)
        if not isinstance(data, dict):
            return None
        return TradyticsObservation(data, "cached" if stamp - saved < ttl else "stale",
                                    observed_at=datetime.fromtimestamp(saved, timezone.utc), as_of=_instant(value_time))
    except (OSError, ValueError, OverflowError, TypeError, RecursionError, sqlite3.Error, zlib.error):
        return None


def _claim(path: Path, key: str, current: datetime, ttl: int) -> _Admission:
    stamp = current.timestamp()
    midnight = current.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=0.25)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for statement in _SCHEMA:
                db.execute(statement)
            recent = db.execute("SELECT 1 FROM tradytics_reply WHERE cache_key=? AND observed>? AND observed<=? LIMIT 1",
                                (key, stamp - ttl, stamp)).fetchone()
            if recent:
                return _Admission(status="cached")
            row = db.execute("SELECT lease, retry_at, status, reason FROM tradytics_query WHERE cache_key=?", (key,)).fetchone()
            if row is not None:
                lease, retry_at, status, reason = row
                if lease > stamp:
                    return _Admission(reason="request_pending", pending=True)
                if retry_at > stamp:
                    return _Admission(status=status, reason=reason)
            pause = db.execute("SELECT retry_at FROM tradytics_pause WHERE id=1").fetchone()
            if pause and pause[0] > stamp:
                return _Admission(status="quota", reason="provider_rate_limit")
            db.execute("DELETE FROM tradytics_attempt WHERE started<?", (min(midnight, stamp - 60),))
            minute_count, day_count = db.execute(
                "SELECT count(CASE WHEN started>? THEN 1 END), count(CASE WHEN started>=? THEN 1 END) FROM tradytics_attempt",
                (stamp - 60, midnight),
            ).fetchone()
            if minute_count >= _MINUTE_LIMIT or day_count >= _DAY_LIMIT:
                return _Admission(status="quota", reason="local_minute_limit" if minute_count >= _MINUTE_LIMIT else "local_day_limit")
            token = uuid4().hex
            db.execute("INSERT INTO tradytics_attempt VALUES (?)", (stamp,))
            db.execute("INSERT INTO tradytics_query VALUES (?, ?, ?, 0, NULL, NULL, ?) ON CONFLICT(cache_key) DO UPDATE SET "
                       "token=excluded.token, lease=excluded.lease, retry_at=0, status=NULL, reason=NULL, updated=excluded.updated",
                       (key, token, stamp + _LEASE, stamp))
            db.execute("DELETE FROM tradytics_query WHERE updated<?", (stamp - _RETAIN,))
            return _Admission(lease_token=token)
    except (OSError, sqlite3.Error):
        return _Admission(reason="quota_storage_unavailable")


def _complete(path: Path, key: str, lease: str, reply: TradyticsObservation, retry_after: int) -> None:
    stamp = _now().timestamp()
    try:
        with closing(sqlite3.connect(path, timeout=0.25)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if retry_after:
                db.execute("INSERT INTO tradytics_pause VALUES (1,?) ON CONFLICT(id) DO UPDATE SET retry_at=max(retry_at,excluded.retry_at)",
                           (stamp + retry_after,))
            finished = db.execute(
                "UPDATE tradytics_query SET token=NULL, lease=0, retry_at=?, status=?, reason=?, updated=? WHERE cache_key=? AND token=?",
                (stamp + (retry_after or _FAILURE_COOLDOWN) if reply.data is None else 0,
                 reply.status, reply.reason, stamp, key, lease),
            )
            if finished.rowcount != 1 or reply.data is None or reply.observed_at is None:
                return
            body = json.dumps(reply.data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
            if len(body) > _MAX_BODY:
                return
            db.execute("INSERT INTO tradytics_reply (cache_key,observed,provider_time,body) VALUES (?,?,?,?)",
                       (key, reply.observed_at.timestamp(), reply.as_of.isoformat() if reply.as_of else None, zlib.compress(body, level=3)))
            db.execute("DELETE FROM tradytics_reply WHERE observed<?", (stamp - _RETAIN,))
            db.execute("DELETE FROM tradytics_reply WHERE id IN (SELECT id FROM tradytics_reply ORDER BY observed DESC,id DESC LIMIT -1 OFFSET ?)",
                       (_MAX_EDITIONS,))
    except (OSError, ValueError, TypeError, RecursionError, sqlite3.Error):
        pass  # Reservation was committed before the network. Never return a credential in an error.


def _retry_after(value: str) -> int:
    return max(1, min(int(value), 86400)) if value.isascii() and value.isdigit() and len(value) <= 6 else 60


def _finite_float(value: str) -> float | None:
    number = float(value)
    return number if math.isfinite(number) else None


def _request(endpoint: str, params: dict, key: str) -> tuple[TradyticsObservation, int]:
    deadline = time.monotonic() + _HTTP_TIMEOUT
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json", "Accept-Encoding": "identity"}
    try:
        with httpx.stream("GET", _ORIGIN + endpoint, params=params, headers=headers, timeout=_HTTP_TIMEOUT,
                          follow_redirects=False) as response:
            if response.status_code == 429:
                return TradyticsObservation(status="quota", reason="provider_rate_limit"), _retry_after(response.headers.get("Retry-After", ""))
            if response.status_code != 200:
                reason = {401: "invalid_credentials", 402: "provider_payment_required", 403: "missing_scope", 404: "not_found"}
                return TradyticsObservation(reason=reason.get(response.status_code, "provider_unavailable")), 0
            length = response.headers.get("Content-Length", "")
            if length.isascii() and length.isdigit() and (len(length) > 10 or int(length) > _MAX_BODY):
                return TradyticsObservation(reason="invalid_provider_payload"), 0
            body = bytearray()
            for chunk in response.iter_bytes():
                if len(body) + len(chunk) > _MAX_BODY or time.monotonic() > deadline:
                    return TradyticsObservation(reason="invalid_provider_payload"), 0
                body.extend(chunk)
        # Ignore provider error text, and do not store an unexpected echoed credential.
        if key.encode() in body:
            return TradyticsObservation(reason="invalid_provider_payload"), 0
        doc = json.loads(body, parse_constant=lambda _: None, parse_float=_finite_float)
        if not isinstance(doc, dict) or doc.get("error") or not isinstance(doc.get("data"), (dict, list)):
            return TradyticsObservation(reason="invalid_provider_payload"), 0
        if key in json.dumps(doc, ensure_ascii=False):
            return TradyticsObservation(reason="invalid_provider_payload"), 0
        meta = doc.get("meta")
        envelope = meta if isinstance(meta, dict) and "as_of" in meta else doc
        advertised = envelope.get("as_of")
        as_of = _instant(advertised)
        if "as_of" in envelope and as_of is None:
            return TradyticsObservation(reason="invalid_provider_timestamp"), 0
        observed = _now()
        if as_of and as_of > observed:
            return TradyticsObservation(reason="future_provider_timestamp"), 0
        return TradyticsObservation(doc, "fresh", observed_at=observed, as_of=as_of), 0
    except (httpx.HTTPError, ValueError, OSError, RecursionError, UnicodeError):
        return TradyticsObservation(reason="provider_unavailable"), 0


def _fallback(retained: TradyticsObservation | None, failure: TradyticsObservation) -> TradyticsObservation:
    return replace(retained, status="stale", reason=failure.reason, pending=failure.pending) if retained else failure


def read_tradytics(
    endpoint: str, *, params: Mapping[str, str | int | bool], db_manager=None, config=None, refresh: bool = True,
    as_of: datetime | None = None,
) -> TradyticsObservation:
    """Read a validated query. An explicit as-of cutoff is always cache-only."""
    values = _normalized(endpoint, params)
    if values is None:
        return TradyticsObservation(reason="unsupported_request")
    current = _now()
    cutoff = _instant(as_of) if as_of is not None else current
    if cutoff is None or cutoff > current:
        return TradyticsObservation(reason="invalid_as_of")
    path = _path(db_manager)
    ttl, _ = _POLICIES[endpoint]
    cache_key = endpoint + "?" + json.dumps(values, sort_keys=True, separators=(",", ":"))
    retained = _read(path, cache_key, cutoff, ttl)
    if retained and retained.status == "cached":
        return retained
    if as_of is not None or not refresh:
        return retained or TradyticsObservation(reason="no_cached_observation")
    api_key = _api_key(config)
    if not api_key:
        return _fallback(retained, TradyticsObservation(status="unconfigured", reason="missing_api_key"))
    if path is None:
        return _fallback(retained, TradyticsObservation(reason="quota_storage_unavailable"))
    admission = _claim(path, cache_key, _now(), ttl)
    if admission.lease_token is None:
        if admission.status == "cached":
            return _read(path, cache_key, _now(), ttl) or TradyticsObservation(reason="cache_unavailable")
        return _fallback(retained, TradyticsObservation(status=admission.status, reason=admission.reason, pending=admission.pending))
    reply, retry_after = _request(endpoint, values, api_key)
    _complete(path, cache_key, admission.lease_token, reply, retry_after)
    return reply if reply.data is not None else _fallback(retained, reply)
