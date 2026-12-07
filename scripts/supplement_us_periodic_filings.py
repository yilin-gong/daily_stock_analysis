#!/usr/bin/env python3
"""Fill a public SEC snapshot from its own original, accepted inline XBRL filings."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services.us_periodic_inline import _BODY_LIMIT, filing_facts  # noqa: E402
from src.services.us_quarterly_earnings import _filings  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--period-end", nargs="+", required=True)
    args = parser.parse_args()
    with gzip.open(args.snapshot, "rb") as handle:
        snapshot = json.loads(handle.read(4 * 1024 * 1024 + 1))
    cik = snapshot["cik"]
    filings = _filings(snapshot["filings"], cik, datetime.now(timezone.utc))
    archive = snapshot["facts"]["facts"]
    collector = snapshot["collector"]
    downloaded = {item["url"]: item for item in collector.get("periodic_sources", [])}
    for end in args.period_end:
        matches = [filing for filing in filings.values() if filing.end.isoformat() == end]
        if len(matches) != 1:
            parser.error(f"Expected one unambiguous original periodic filing for {end}")
        filing = matches[0]
        request = Request(filing.url, headers={"User-Agent": "DailyStockAnalysis EDGAR client (https://github.com/ZhuLinsen/daily_stock_analysis)",
                                               "Accept-Encoding": "identity"})
        with urlopen(request, timeout=8) as response:
            if response.geturl() != filing.url:
                parser.error("The official filing returned an unexpected redirect")
            body = response.read(_BODY_LIMIT + 1)
        if len(body) > _BODY_LIMIT:
            parser.error("The original filing exceeded the collection bound")
        facts = filing_facts(body, cik, filing)
        if not facts:
            parser.error(f"No validated inline XBRL values in the original filing for {end}")
        for namespace, concepts in facts.items():
            for name, tag in concepts.items():
                units = archive.setdefault(namespace, {}).setdefault(name, {}).setdefault("units", {})
                for unit, rows in tag["units"].items():
                    current = units.setdefault(unit, [])
                    original_contexts = {(row.get("accn"), row.get("start"), row.get("end")) for row in current}
                    current.extend(row for row in rows if (row["accn"], row["start"], row["end"]) not in original_contexts)
        downloaded[filing.url] = {"url": filing.url, "sha256": hashlib.sha256(body).hexdigest(),
                                 "accepted_at": filing.accepted_at.isoformat(), "retrieved_at": datetime.now(timezone.utc).isoformat()}
        time.sleep(.25)
    collector["periodic_sources"] = sorted(downloaded.values(), key=lambda row: row["accepted_at"], reverse=True)
    snapshot["source_fetched_at"] = max(snapshot["source_fetched_at"], collector["periodic_sources"][0]["retrieved_at"])
    payload = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    temporary = args.snapshot.with_suffix(".tmp")
    temporary.write_bytes(gzip.compress(payload, compresslevel=9, mtime=0))
    temporary.replace(args.snapshot)


if __name__ == "__main__":
    main()
