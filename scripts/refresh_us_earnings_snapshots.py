#!/usr/bin/env python3
"""Collect compact, dated SEC CompanyFacts and filing metadata for an explicit public symbol set."""

from __future__ import annotations

import argparse
import gzip
import json
import sqlite3
import sys
from collections.abc import Mapping
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from src.services import us_filing_source as sec  # noqa: E402
from src.services.us_quarterly_earnings import _COST_BY_CIK, _CONCEPTS, _has_results_item, normalize_quarterly_earnings  # noqa: E402

_FACTS_DAYS = 5 * 366 + 100  # Preserve the prior YTD leg at the beginning of the rolling window.
_MAX_SYMBOLS = 120
_MAX_RAW_BYTES = 4 * 1024 * 1024
_MAX_COMPRESSED_BYTES = 512 * 1024
_MAX_TOTAL_BYTES = 12 * 1024 * 1024
_DEFAULT_OUTPUT = _ROOT / "resources" / "us_earnings" / "filings"
_PERIODIC = frozenset({"10-K", "10-K/A", "10-Q", "10-Q/A", "20-F", "20-F/A", "40-F", "40-F/A"})
_RESULTS = frozenset({"8-K", "8-K/A"})


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def compact_snapshot(source: dict[str, Any], *, now: datetime) -> dict[str, Any] | None:
    """Keep original SEC rows required for the existing point-in-time normalizer."""
    if (source.get("source") != "sec_edgar" or source.get("source_quality") != "fresh"
            or source.get("reason") in {"provider_pending", "filings_unavailable"}):
        return None
    code, cik = source.get("symbol"), source.get("cik")
    if not isinstance(code, str) or sec._ticker(code) != code or not isinstance(cik, str) or sec._cik(cik) != cik:
        return None
    fetched_at = sec._acceptance(source.get("source_fetched_at"))
    if fetched_at is None or datetime.fromisoformat(fetched_at) > now:
        return None
    earliest = (now.date() - timedelta(days=_FACTS_DAYS)).isoformat()
    raw_filings = source.get("filings")
    if not isinstance(raw_filings, list):
        return None
    filings = []
    for row in raw_filings:
        item = _mapping(row)
        form, accession, accepted_at = item.get("form"), item.get("accession"), sec._acceptance(item.get("accepted_at"))
        if (not isinstance(form, str) or not isinstance(accession, str) or accepted_at is None
                or accepted_at[:10] < earliest or datetime.fromisoformat(accepted_at) > now):
            continue
        if form in _PERIODIC or (form in _RESULTS and _has_results_item(item.get("items"))):
            filings.append(row)
    accessions = {row["accession"] for row in filings}
    raw_facts = _mapping(source.get("facts"))
    if raw_facts and sec._cik(raw_facts.get("cik")) != cik:
        return None
    namespaces = _mapping(raw_facts.get("facts"))
    facts: dict[str, Any] = {}
    retained_concepts = {concept for choices in _CONCEPTS.values() for concept in choices}
    if cost := _COST_BY_CIK.get(cik):
        retained_concepts.add(cost)
    for concept in retained_concepts:
        namespace, tag = concept.split(":", 1)
        unit_rows = _mapping(_mapping(_mapping(namespaces.get(namespace)).get(tag)).get("units"))
        retained = {}
        for unit, rows in unit_rows.items():
            if not isinstance(rows, list):
                continue
            points = [row for row in rows if isinstance(row, dict) and isinstance(row.get("accn"), str) and row["accn"] in accessions
                      and (end := sec._date(row.get("end"))) is not None and end >= earliest]
            if points:
                retained[unit] = points
        if retained:
            facts.setdefault(namespace, {})[tag] = {"units": retained}
    snapshot = {
        "snapshot_schema_version": 1,
        "symbol": code,
        "cik": cik,
        "source": "sec_edgar",
        "source_fetched_at": fetched_at,
        "source_quality": "fresh",
        "status": source.get("status"),
        "reason": source.get("reason"),
        "archive_limited": bool(source.get("archive_limited")),
        "collector": {
            "directory_url": sec._TICKERS,
            "submissions_url": f"{sec._SUBMISSIONS}CIK{cik}.json",
            "companyfacts_url": f"{sec._FACTS}CIK{cik}.json",
            "earliest_retained_date": earliest,
        },
        "facts": {"cik": raw_facts["cik"], "entityName": raw_facts.get("entityName"), "facts": facts} if facts else {},
        "filings": filings,
    }
    verified = normalize_quarterly_earnings(code, snapshot, as_of=now)
    return snapshot if verified["quarters"] or verified["recent_announcements"] else None


def _discard_issuer_cache(path: Path | None) -> None:
    if path is None or not path.is_file():
        return
    with closing(sqlite3.connect(path, timeout=0.3)) as connection, connection:
        # Keep the official directory for this collection. SQLite can reuse the
        # previous issuer's raw payload pages without retaining a raw universe.
        connection.execute("DELETE FROM edgar_cache WHERE cache_key <> 'ticker-map'")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", nargs="+", required=True, help="Explicit public U.S. issuer tickers")
    parser.add_argument("--output", type=Path, default=_DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    symbols = list(dict.fromkeys(sec._ticker(symbol) for symbol in args.symbols))
    if None in symbols or len(symbols) > _MAX_SYMBOLS:
        parser.error(f"Provide valid U.S. ticker symbols, up to {_MAX_SYMBOLS} at a time.")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    total_bytes = sum(file.stat().st_size for file in output.glob("*.json.gz"))
    saved = 0
    with TemporaryDirectory(prefix="dsa-sec-collect-") as directory:
        cache = Path(directory) / "snapshot.sqlite3"
        db_manager = SimpleNamespace(_db_url=f"sqlite:///{cache}")
        raw_cache = sec._cache_path(db_manager)
        for symbol in symbols:
            try:
                source = sec.get_filing_source(symbol, db_manager=db_manager)
            finally:
                _discard_issuer_cache(raw_cache)
            now = datetime.now(timezone.utc)
            snapshot = compact_snapshot(source, now=now)
            if snapshot is None:
                print(f"{symbol}: skipped ({source.get('reason') or 'no_verified_quarters_or_announcements'})")
                continue
            raw = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
            payload = gzip.compress(raw, compresslevel=9, mtime=0) if len(raw) <= _MAX_RAW_BYTES else b""
            path = output / f"{symbol}.json.gz"
            previous_bytes = path.stat().st_size if path.exists() else 0
            if not payload or len(payload) > _MAX_COMPRESSED_BYTES or total_bytes + len(payload) - previous_bytes > _MAX_TOTAL_BYTES:
                print(f"{symbol}: skipped (snapshot_byte_limit)")
                continue
            temporary = path.with_suffix(".tmp")
            temporary.write_bytes(payload)
            temporary.replace(path)
            total_bytes += len(payload) - previous_bytes
            saved += 1
            print(f"{symbol}: saved CIK {snapshot['cik']} ({len(payload)} bytes)")
    print(f"Verified snapshots saved: {saved}/{len(symbols)}")
    return 0 if saved else 1


if __name__ == "__main__":
    raise SystemExit(main())
