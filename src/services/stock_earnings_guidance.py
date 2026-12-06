"""Attach point-in-time management guidance to verified company quarters."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from src.services.us_earnings_exhibit_eps import _safe_document
from src.services.us_filing_source import _bundled_ticker_map, _ticker
from src.services.us_quarterly_earnings import _date, _instant, _number

_SEED = Path(__file__).with_name("us_historical_issuer_guidance.json")
_SEED_LIMIT = 512_000
_ET = ZoneInfo("America/New_York")
_DATE_ONLY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_SEC_ACCESSION_IN_PATH = re.compile(r"/Archives/edgar/data/[0-9]+/([0-9]{10})([0-9]{2})([0-9]{6})/[^/]+")
_ISSUER_HOSTS = {
    "AAPL": {"www.apple.com", "investor.apple.com"},
    "AMZN": {"ir.aboutamazon.com", "www.aboutamazon.com"},
    "ARM": {"www.arm.com", "investors.arm.com"},
    "GFS": {"gf.com", "investors.gf.com"},
    "MSFT": {"www.microsoft.com", "news.microsoft.com"},
    "NBIS": {"nebius.com", "ir.nebius.com", "group.nebius.com"},
    "NOK": {"www.nokia.com"},
    "NVDA": {"investor.nvidia.com", "nvidianews.nvidia.com"},
    "TSLA": {"ir.tesla.com", "digitalassets.tesla.com"},
}
_ISSUER_ZONES = {"NOK": ZoneInfo("Europe/Helsinki")}


def _guidance_catalog(key: str) -> dict[str, tuple[dict, ...]]:
    try:
        with _SEED.open("rb") as handle:
            body = handle.read(_SEED_LIMIT + 1)
        if len(body) > _SEED_LIMIT:
            return {}
        seed = json.loads(body)
    except (OSError, ValueError):
        return {}
    if not isinstance(seed, dict) or seed.get("version") != 1 or not isinstance(seed.get(key), list):
        return {}
    grouped = defaultdict(list)
    for item in seed[key]:
        if isinstance(item, dict) and (code := _ticker(item.get("symbol"))) and code == item["symbol"]:
            grouped[code].append(item)
    return {code: tuple(items) for code, items in grouped.items()}



@lru_cache(maxsize=1)
def _guidance_by_symbol() -> dict[str, tuple[dict, ...]]:
    return _guidance_catalog("guidance")


@lru_cache(maxsize=1)
def _guidance_notes_by_symbol() -> dict[str, tuple[dict, ...]]:
    return _guidance_catalog("notes")


def _known_by(value, zone: ZoneInfo) -> datetime | None:
    if isinstance(value, str) and _DATE_ONLY.fullmatch(value):
        day = _date(value)
        # A release with a date but no verified time becomes known after the full local day.
        return datetime.combine(day, time.max, zone).astimezone(timezone.utc) if day else None
    return _instant(value)


def _official_url(url, code: str, cik: str | None, accession=None) -> bool:
    if not isinstance(url, str) or any(char.isspace() for char in url):
        return False
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.username is not None or parsed.password is not None or parsed.port not in (None, 443):
            return False
    except ValueError:
        return False
    if parsed.hostname == "www.sec.gov":
        if not cik or not (match := _SEC_ACCESSION_IN_PATH.fullmatch(parsed.path)):
            return False
        observed_accession = "-".join(match.groups())
        return (accession is None or accession == observed_accession) and _safe_document(url, cik, observed_accession)
    return accession is None and parsed.hostname in _ISSUER_HOSTS.get(code, ()) and bool(parsed.path.strip("/"))


def _guidance(row, quarter, *, as_of: datetime, code: str, cik: str | None, zone: ZoneInfo) -> dict | None:
    metric, basis, currency = row.get("metric"), row.get("basis"), row.get("currency")
    low, high = _number(row.get("low")), _number(row.get("high"))
    label, url = row.get("source_label"), row.get("source_url")
    scope = row.get("scope", "consolidated")
    adjustment = row.get("adjustment_basis")
    share_basis = row.get("share_basis")
    if (metric not in ("revenue", "eps") or basis not in ("reported", "adjusted") or scope != "consolidated"
            or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency) or currency != quarter.get("currency")
            or low is None or high is None or low > high or (metric == "revenue" and low < 0)
            or not isinstance(label, str) or not 0 < len(label.strip()) <= 140
            or not _official_url(url, code, cik, row.get("filing_accession"))):
        return None
    end = _date(quarter.get("period_end"))
    if (end is None or row.get("period_end") != end.isoformat() or row.get("issued_for_period_end", end.isoformat()) != end.isoformat()
            or any(row.get(key, quarter.get(key)) != quarter.get(key) for key in ("fiscal_year", "fiscal_quarter", "accounting_basis"))):
        return None
    known = _known_by(row.get("issued_at"), zone)
    midnight = datetime.combine(end + timedelta(days=1), time.min, zone)
    if known is None or known > as_of or known >= midnight:
        return None
    if any(value is not None and (not isinstance(value, str) or not 0 < len(value.strip()) <= 200)
           for value in (adjustment, share_basis)):
        return None
    result = {"low": low, "high": high, "basis": basis, "currency": currency, "source_url": url,
              "source_label": label.strip(), "known_by": known.isoformat()}
    if adjustment:
        result["adjustment_basis"] = adjustment
    return result


def _reported_revenue(quarter, *, as_of: datetime, code: str, cik: str | None, zone: ZoneInfo) -> tuple | None:
    if quarter.get("accounting_basis") not in ("us_gaap", "ifrs"):
        return None
    method = (quarter.get("metric_methods") or {}).get("revenue")
    if method not in ("reported", "annual_less_ytd", "ytd_difference"):
        return None
    value = _number((quarter.get("metrics") or {}).get("revenue"))
    proofs = (quarter.get("metric_filings") or {}).get("revenue")
    if value is None or value < 0 or not proofs or len(proofs) != (1 if method == "reported" else 2):
        return None
    evidence = []
    for proof in proofs:
        if not isinstance(proof, Mapping):
            return None
        known = _instant(proof.get("known_by") or proof.get("accepted_at") or proof.get("published_at"))
        url = proof.get("url")
        if (known is None or known > as_of or proof.get("form") == "424B4"
                or not _official_url(url, code, cik, proof.get("accession"))):
            return None
        evidence.append((known, url))
    known, url = max(evidence)
    if known.astimezone(zone).date() < _date(quarter["period_end"]):
        return None
    return value, url, known


def _paired_actual(row, forecast, *, as_of: datetime, code: str, cik: str | None, zone: ZoneInfo) -> tuple | None:
    proof = row.get("matching_actual")
    if not isinstance(proof, dict):
        return None
    # The evidence must document a common adjustment definition (or the same
    # issued diluted share basis for reported EPS). No cross-source fallback.
    basis_key = "adjustment_basis" if forecast["basis"] == "adjusted" else "share_basis"
    measure = row.get(basis_key)
    if not isinstance(measure, str) or not 0 < len(measure.strip()) <= 200 or proof.get(basis_key) != measure:
        return None
    if (proof.get("scope", "consolidated") != "consolidated"
            or any(proof.get(key, row[key]) != row[key] for key in ("period_end", "metric", "currency", "basis"))):
        return None
    value, url = _number(proof.get("value")), proof.get("source_url")
    known = _known_by(proof.get("issued_at"), zone)
    if (value is None or (row["metric"] == "revenue" and value < 0) or known is None or known > as_of
            or known <= _instant(forecast["known_by"]) or known.astimezone(zone).date() < _date(row["period_end"])
            or url == forecast["source_url"] or not _official_url(url, code, cik, proof.get("filing_accession"))):
        return None
    return value, url, known


def _select(choices, quarter, *, as_of: datetime, code: str, cik: str | None, zone: ZoneInfo) -> dict | None:
    latest = max(_instant(forecast["known_by"]) for _, forecast in choices)
    editions = [(row, forecast) for row, forecast in choices if _instant(forecast["known_by"]) == latest]
    signatures = {(f["low"], f["high"], f["basis"], f["currency"], f.get("adjustment_basis"), row.get("share_basis"))
                  for row, f in editions}
    if len(signatures) != 1:
        return None
    row, forecast = min(editions, key=lambda pair: pair[1]["source_url"])
    context = {"as_of": as_of, "code": code, "cik": cik, "zone": zone}
    if row["metric"] == "revenue" and forecast["basis"] == "reported":
        actual = _reported_revenue(quarter, **context)
    else:
        pairs = [_paired_actual(candidate, version, **context) for candidate, version in editions]
        proved = [pair for pair in pairs if pair is not None]
        actual = min(proved, key=lambda pair: (pair[2], pair[1])) if len({pair[0] for pair in proved}) == 1 else None
    if actual is None or actual[2] <= latest:
        return forecast
    value, url, known = actual
    outcome = "below" if value < forecast["low"] else "above" if value > forecast["high"] else "within"
    return {**forecast, "actual": value, "actual_source_url": url, "actual_known_by": known.isoformat(), "outcome": outcome}


def _guidance_note(row, quarter, *, as_of: datetime, code: str, cik: str | None, zone: ZoneInfo) -> dict | None:
    metric, target_year = row.get("metric"), row.get("target_year")
    low, high = _number(row.get("low")), _number(row.get("high"))
    label, url, currency = row.get("source_label"), row.get("source_url"), row.get("currency")
    end, known = _date(quarter.get("period_end")), _known_by(row.get("issued_at"), zone)
    if (metric not in ("year_end_arr", "fiscal_year_revenue") or type(target_year) is not int
            or low is None or high is None or not 0 < low <= high
            or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)
            or not isinstance(label, str) or not 0 < len(label.strip()) <= 140
            or not _official_url(url, code, cik, row.get("filing_accession"))
            or not end or not known or known > as_of
            or not 0 <= (known.astimezone(zone).date() - end).days <= 120
            or not end.year <= target_year <= end.year + 2):
        return None
    return {"metric": metric, "target_year": target_year, "low": low, "high": high, "currency": currency,
            "source_label": label.strip(), "source_url": url, "known_by": known.isoformat()}


def attach_issuer_guidance(history: Mapping, *, as_of: datetime) -> dict:
    """Read reviewed issuer guidance only. Never treats analyst consensus as a company target."""
    code = _ticker(history.get("symbol"))
    cutoff = _instant(as_of)
    guidance_keys = {"issuer_guidance", "issuer_guidance_notes"}
    quarters = [{key: value for key, value in row.items() if key not in guidance_keys}
                if guidance_keys.intersection(row) else row for row in (history.get("quarters") or ())]
    result = {**history, "quarters": quarters} if "quarters" in history else dict(history)
    if not code or cutoff is None or not quarters or history.get("reason") in ("fund_not_applicable", "issuer_mismatch"):
        return result
    notes = _guidance_notes_by_symbol().get(code, ())
    grouped = defaultdict(list)
    for row in _guidance_by_symbol().get(code, ()):
        period = row.get("period_end")
        if isinstance(period, str):
            grouped[period].append(row)
    if not grouped and not notes:
        return result
    cik = history.get("cik") or _bundled_ticker_map().get(code)
    if not isinstance(cik, str) or not re.fullmatch(r"[0-9]{10}", cik) or not int(cik):
        cik = None
    zone = _ISSUER_ZONES.get(code, _ET)
    context = {"as_of": cutoff, "code": code, "cik": cik, "zone": zone}
    updated = []
    for quarter in quarters:
        choices = defaultdict(list)
        for row in grouped.get(quarter["period_end"], ()):
            if forecast := _guidance(row, quarter, **context):
                choices[row["metric"]].append((row, forecast))
        grade = {metric: observation for metric, candidates in choices.items()
                 if (observation := _select(candidates, quarter, **context)) is not None}
        period_notes = [note for row in notes if row.get("period_end") == quarter["period_end"]
                        and (note := _guidance_note(row, quarter, **context)) is not None]
        fields = {}
        if grade:
            fields["issuer_guidance"] = grade
        if period_notes:
            fields["issuer_guidance_notes"] = period_notes
        updated.append({**quarter, **fields} if fields else quarter)
    return {**result, "quarters": updated}
