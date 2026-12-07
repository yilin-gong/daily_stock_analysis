"""Reconcile GAAP/IFRS quarterly company releases with dated regulatory filings."""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, time, timedelta, timezone
from math import isclose
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from src.services.alpaca_volume_data import alpaca_volume_symbol
from src.services.us_quarterly_earnings import (
    _METRICS, _REQUIRED, _ROWS, _date, _instant, _number, _prior_number, _quarter_index, load_quarterly_earnings,
)

logger = logging.getLogger(__name__)
# Each adapter checks the company's own site or exact issuer filing before publishing a row.
_ISSUER_CIK = {
    "AAPL": "0000320193", "NVDA": "0001045810", "ARM": "0001973239", "NOK": "0000924613",
    "GFS": "0001709048", "NBIS": "0001513845", "ANT": "0002130357", "NEE": "0000753308", "CRDO": "0001807794",
}


def _releases(symbol, as_of, db_manager, filing_source):
    if symbol in ("AAPL", "NVDA", "NEE", "CRDO"):
        from src.services.us_issuer_quarter_releases import get_issuer_quarter_releases as fetch
    elif symbol in ("ARM", "NOK"):
        from src.services.us_foreign_issuer_results import get_us_foreign_issuer_results as fetch
    else:
        from src.services.us_additional_issuer_results import get_additional_issuer_results
        return get_additional_issuer_results(symbol, as_of=as_of, db_manager=db_manager, filing_source=filing_source)
    return fetch(symbol, as_of=as_of, db_manager=db_manager)


def _public_url(value):
    try:
        url = urlsplit(value) if isinstance(value, str) else None
        return bool(url and url.scheme == "https" and url.hostname and not url.username and not url.password
                    and url.port in (None, 443) and not any(c.isspace() for c in value))
    except ValueError:
        return False


def _release_quarter(symbol, raw, cutoff):
    if not isinstance(raw, dict) or raw.get("symbol") != symbol or not _public_url(raw.get("source_url")):
        return None
    start, end, announced = (_date(raw.get(k)) for k in ("period_start", "period_end", "published_date"))
    known, published = _instant(raw.get("known_by")), _instant(raw.get("published_at"))
    if (not start or not end or not announced or not 74 <= (end - start).days <= 111
            or announced < end or known is None or known > cutoff or (published and published > known)
            or (raw.get("published_at") is not None and not published)):
        return None
    local_zone = ZoneInfo("Europe/Helsinki" if symbol == "NOK" else "America/New_York")
    earliest = datetime.combine(announced, time.min, tzinfo=local_zone)
    if known < earliest or (published and published < earliest):
        return None
    year, number = raw.get("fiscal_year"), raw.get("fiscal_quarter")
    currency, basis = raw.get("currency"), raw.get("accounting_basis")
    if (type(year) is not int or abs(year - end.year) > 1 or type(number) is not int or not 1 <= number <= 4
            or not re.fullmatch("[A-Z]{3}", currency or "") or basis not in ("us_gaap", "ifrs")):
        return None
    values = raw.get("metrics")
    if not isinstance(values, dict):
        return None
    metrics = {name: _number(values.get(name)) for name in _METRICS}
    if all(metrics[name] is None for name in _REQUIRED):
        return None
    filing = {"source_kind": "issuer_release", "source_label": raw.get("source_label"), "form": "Earnings release",
              "filed": announced.isoformat(), "accepted_at": None, "accession": None, "url": raw["source_url"],
              "published_at": published.isoformat() if published else None, "known_by": known.isoformat()}
    if raw.get("source_kind") == "sec_filing":
        from src.services.us_earnings_exhibit_eps import _safe_document
        accession, cik = raw.get("accession"), raw.get("cik")
        accepted = _instant(raw.get("accepted_at"))
        form = "424B4" if symbol == "ANT" else "8-K"
        if (raw.get("form") != form or accepted != known or cik != _ISSUER_CIK.get(symbol)
                or not isinstance(accession, str) or not _safe_document(raw["source_url"], cik, accession)):
            return None
        filing.update(source_kind="sec_filing", form=form, accepted_at=accepted.isoformat(), accession=accession)
    inputs = {k: [filing] for k, value in metrics.items() if value is not None}
    for metric, extra in (raw.get("metric_evidence") or {}).items():
        if metric not in inputs:
            continue
        proof_time = _instant(extra.get("known_by")) if isinstance(extra, dict) else None
        proof_pub = _instant(extra.get("published_at")) if isinstance(extra, dict) else None
        proof_day = _date(extra.get("published_date")) if isinstance(extra, dict) else None
        if (not proof_time or not proof_day or not _public_url(extra.get("source_url")) or proof_time > cutoff
                or proof_time < datetime.combine(proof_day, time.min, tzinfo=local_zone) or proof_day < end
                or (extra.get("published_at") is not None and (not proof_pub or proof_pub > proof_time))):
            metrics[metric] = None
            inputs.pop(metric)
            continue
        inputs[metric] = [{**filing, "filed": proof_day.isoformat(), "known_by": proof_time.isoformat(),
                           "published_at": proof_pub.isoformat() if proof_pub else None,
                           "source_label": extra.get("source_label"), "url": extra["source_url"]}]
    methods = {k: "reported" for k, v in metrics.items() if v is not None}
    supplied_methods = raw.get("metric_methods") or {}
    if "gross_profit" in methods and supplied_methods.get("gross_profit") == "revenue_less_cost":
        methods["gross_profit"] = "revenue_less_cost"
    if "gross_margin_pct" in methods and supplied_methods.get("gross_margin_pct") == "derived_ratio":
        methods["gross_margin_pct"] = "derived_ratio"
    if metrics["gross_margin_pct"] is None and metrics["gross_profit"] is not None and (metrics["revenue"] or 0) > 0:
        metrics["gross_margin_pct"] = _number(100 * metrics["gross_profit"] / metrics["revenue"])
        if metrics["gross_margin_pct"] is not None:
            methods["gross_margin_pct"] = "derived_ratio"
            inputs["gross_margin_pct"] = list(inputs["gross_profit"])
            inputs["gross_margin_pct"].extend(f for f in inputs["revenue"] if f not in inputs["gross_margin_pct"])
    net_attributable = (raw.get("metric_scopes") or {}).get("net_income") == "issuer_attributable"
    scopes = {"net_income": "issuer_attributable"} if metrics["net_income"] is not None and net_attributable else {}
    return {
        "metric_scopes": scopes,
        "period_start": start.isoformat(), "period_end": end.isoformat(), "fiscal_year": year, "fiscal_quarter": number,
        "currency": currency, "accounting_basis": basis, "filing": filing, "metrics": metrics,
        "metric_methods": methods, "metric_filings": inputs, "comparisons": {"yoy": {}, "qoq": {}},
    }


def _key(row):
    return row["fiscal_year"], row["fiscal_quarter"]


def _supplement(formal, release):
    if any(formal.get(k) != release[k] for k in ("period_start", "period_end", "currency", "accounting_basis")):
        return set()
    # Revised or economically different statements must remain independently attributable.
    overlap = [k for k in ("revenue", "net_income") if formal["metrics"].get(k) is not None
               and release["metrics"][k] is not None]
    if "net_income" in overlap and _income_scope(formal) != _income_scope(release):
        overlap.remove("net_income")
    if not overlap or not all(isclose(formal["metrics"][k], release["metrics"][k], rel_tol=0.0005) for k in overlap):
        return set()
    added = {k for k in _METRICS if formal["metrics"].get(k) is None and release["metrics"][k] is not None}
    for k in added:
        formal["metrics"][k] = release["metrics"][k]
        formal["metric_methods"][k] = release["metric_methods"][k]
        formal["metric_filings"][k] = release["metric_filings"][k]
    if "net_income" in added and (scope := _income_scope(release)):
        formal.setdefault("metric_scopes", {})["net_income"] = scope
    return added


def _income_scope(quarter):
    return (quarter.get("metric_scopes") or {}).get("net_income")


def _compare_releases(row, prior, mode, affected, evidence, *, require_comparator):
    if not prior or row["currency"] != prior["currency"] or row.get("accounting_basis") != prior.get("accounting_basis"):
        return
    start, end = _date(row["period_start"]), _date(row["period_end"])
    older_start, older_end = _date(prior["period_start"]), _date(prior["period_end"])
    if (abs(((end - start) - (older_end - older_start)).days) > 8
            or (mode == "qoq" and start != older_end + timedelta(days=1))
            or (mode == "yoy" and not 350 <= (end - older_end).days <= 380)):
        return
    for metric in affected:
        value, base = row["metrics"].get(metric), prior["metrics"].get(metric)
        if value is None or metric in row["comparisons"][mode]:
            continue
        comparison = evidence.get((prior["period_end"], metric))
        needs_proof = (base is None or metric == "diluted_eps" or require_comparator
                       or (metric == "net_income" and _income_scope(row) != _income_scope(prior)))
        if needs_proof and not comparison:
            continue
        original = base
        if comparison:
            base, source_url = comparison
        delta = _number(value - base)
        if delta is None:
            continue
        reversal = None
        if metric in ("net_income", "diluted_eps"):
            if base < 0 < value:
                reversal = "loss_to_profit"
            elif base > 0 > value:
                reversal = "profit_to_loss"
        pct = _number(delta / base * 100) if base > 0 and not reversal and metric != "gross_margin_pct" else None
        row["comparisons"][mode][metric] = dict(previous=base, current=value, delta=delta, change_pct=pct,
                                                 turn=reversal, previous_period_end=prior["period_end"])
        if comparison:
            row["comparisons"][mode][metric]["comparison_source_url"] = source_url
            if base != original:
                row["comparisons"][mode][metric]["original_previous"] = original


def _comparison_evidence(raw, release, displayed):
    if any(displayed.get(k) != release[k] for k in ("period_start", "period_end", "currency", "accounting_basis")):
        return {}
    results = {}
    comparatives = {k: dict(v) for k, v in (raw.get("comparison_metrics") or {}).items() if _date(k) and isinstance(v, dict)}
    for day, value in (raw.get("comparison_eps") or {}).items():
        if _date(day):
            comparatives.setdefault(day, {}).setdefault("diluted_eps", value)
    for day, values in comparatives.items():
        for metric, value in values.items():
            # A re-presented baseline must be paired with the current metric in the very same release.
            if (_number(value) is None or release["metrics"].get(metric) is None
                    or displayed["metrics"].get(metric) != release["metrics"][metric]
                    or (metric == "net_income" and _income_scope(displayed) != _income_scope(release))):
                continue
            proofs = release["metric_filings"][metric]
            main = release["filing"]
            if len(proofs) == 1 and all(proofs[0].get(key) == main.get(key) for key in ("url", "known_by")):
                results[day, metric] = value, main["url"]
                continue
            detail = (raw.get("metric_evidence") or {}).get(metric) or {}
            if (detail.get("comparison_metrics") or {}).get(day, {}).get(metric) == value:
                results[day, metric] = value, release["metric_filings"][metric][0]["url"]
    return results


def _sequential_revenue(raw, current, prior, cutoff):
    proof = raw.get("sequential_revenue_evidence")
    if not prior or not isinstance(proof, dict) or prior["period_end"] != proof.get("period_end"):
        return None
    if current["currency"] != prior["currency"] or current.get("accounting_basis") != prior.get("accounting_basis"):
        return None
    value, base = current["metrics"].get("revenue"), prior["metrics"].get("revenue")
    growth = _number(proof.get("published_growth_pct"))
    if (value is None or value != proof.get("current") or base is None or base <= 0
            or base != proof.get("previous") or growth is None or abs((value - base) / base * 100 - growth) > 0.5):
        return None
    stamp, url = _instant(proof.get("known_by")), proof.get("source_url")
    if (not stamp or stamp > cutoff or not _public_url(url)
            or url.rsplit("/", 1)[0] != current["filing"]["url"].rsplit("/", 1)[0]):
        return None
    return base, url


def merge_issuer_quarters(history, releases, *, symbol, as_of):
    """Prefer the originally filed figures; supplement only verified, comparable periods and inputs."""
    if (releases.get("symbol") != symbol or (history.get("cik") and history["cik"] != _ISSUER_CIK.get(symbol))
            or history.get("reason") in ("fund_not_applicable", "issuer_mismatch")):
        return history
    rows = {_key(q): q for q in deepcopy(history["quarters"])}
    originals = set(rows)
    candidates = defaultdict(list)
    for item in releases.get("items", ()):
        quarter = _release_quarter(symbol, item, as_of)
        if quarter:
            candidates[_key(quarter)].append((quarter, item))
    changed, comparisons, statements = {}, {}, {}
    for key, group in candidates.items():
        if len({q["period_end"] for q, _ in group}) != 1:
            continue
        # Distinct dated updates may revise an issuer release. Identical availability times
        # must agree before one of the candidates can be used for the period.
        group.sort(key=lambda entry: _instant(entry[0]["filing"]["known_by"]), reverse=True)
        quarter, raw = group[0]
        if any(q["filing"]["known_by"] == quarter["filing"]["known_by"] and q["metrics"] != quarter["metrics"]
               for q, _ in group[1:]):
            continue
        if key in rows:
            added = _supplement(rows[key], quarter)
        elif any(q["period_end"] == quarter["period_end"] for q in rows.values()):
            continue
        else:
            added = set(quarter["metric_methods"])
            rows[key] = quarter
        comparisons[key] = _comparison_evidence(raw, quarter, rows[key])
        if symbol == "NBIS" and raw.get("sequential_revenue_evidence"):
            statements[key] = raw
        if added:
            changed[key] = added
    shown = sorted(rows.values(), key=lambda q: q["period_end"], reverse=True)
    if shown:
        latest_index = _quarter_index(*_key(shown[0]))
        shown = [row for row in shown if 0 <= latest_index - _quarter_index(*_key(row)) < _ROWS][:_ROWS]
    comparisons_added = False
    for row in shown:
        year, number = key = _key(row)
        for mode, prior_key in (("yoy", (year - 1, number)), ("qoq", _prior_number(year, number))):
            prior = rows.get(prior_key)
            evidence = comparisons.get(key, {})
            if mode == "qoq" and key in statements:
                if revenue := _sequential_revenue(statements[key], row, prior, as_of):
                    evidence[(prior["period_end"], "revenue")] = revenue
            verified = {metric for period, metric in evidence if prior and period == prior["period_end"]}
            affected = changed.get(key, set()) | changed.get(prior_key, set()) | verified
            if affected:
                before = len(row["comparisons"][mode])
                _compare_releases(row, prior, mode, affected, evidence, require_comparator=symbol in {"NOK", "NBIS"})
                comparisons_added |= len(row["comparisons"][mode]) > before
    if not any(_key(row) in changed for row in shown):
        result = {**history, "quarters": shown} if comparisons_added else history
        if releases.get("status") == "pending" or releases.get("reason") == "source_pending":
            return {**result, "status": "partial" if shown else "pending", "reason": "source_pending"}
        if not shown and releases.get("reason") == "no_standalone_issuer_quarters" and _public_url(releases.get("issuer_url")):
            return {**result, "reason": releases["reason"], "issuer_url": releases["issuer_url"]}
        return result
    contiguous = all(_prior_number(*_key(a)) == _key(b) for a, b in zip(shown, shown[1:]))
    coverage = "limited_quarter_coverage" if len(shown) < _ROWS or not contiguous else None
    if not coverage and any(q["metrics"].get(m) is None for q in shown for m in _REQUIRED):
        coverage = "incomplete_metrics"
    uses_sec = any(_key(q) in originals for q in shown)
    sources = [releases, history] if uses_sec else [releases]
    stale = any(s.get("source_quality") == "stale" for s in sources)
    fetched = [stamp for s in sources if (stamp := _instant(s.get("source_fetched_at")))]
    reason = "stale_source" if stale else coverage
    kinds = {proof.get("source_kind", "sec_filing") for row in shown
             for proofs in row["metric_filings"].values() for proof in proofs}
    source = "sec_edgar_and_issuer_ir" if len(kinds) > 1 else "issuer_ir" if "issuer_release" in kinds else "sec_edgar"
    return {**history, "source": source, "quarters": shown,
            "reason": reason, "status": "partial" if reason else "available", "coverage_reason": coverage,
            "source_quality": "stale" if stale else "fresh", "source_fetched_at": min(fetched).isoformat() if fetched else None}


def load_stock_earnings_history(symbol, *, as_of, db_manager=None):
    code = alpaca_volume_symbol(symbol)
    cutoff = _instant(as_of)
    if not code or not cutoff or cutoff > datetime.now(timezone.utc):
        return load_quarterly_earnings(symbol, as_of=as_of, db_manager=db_manager)
    source = None
    if code in {"GFS", "NBIS", "ANT"}:
        # Both the periodic and the 6-K/prospectus readers use this same issuer directory.
        from src.services.us_filing_source import get_filing_source
        try:
            source = get_filing_source(code, db_manager=db_manager)
        except Exception as exc:
            logger.warning("SEC issuer index unavailable for %s (%s)", code, type(exc).__name__)
            source = {}
    history = load_quarterly_earnings(code, as_of=cutoff, db_manager=db_manager, filing_source=source)
    if source and source.get("reason") == "issuer_mismatch":
        return history
    if code in _ISSUER_CIK:
        try:
            releases = _releases(code, cutoff, db_manager, source)
            history = merge_issuer_quarters(history, releases, symbol=code, as_of=cutoff)
        except Exception as exc:
            logger.warning("Issuer quarterly results unavailable for %s (%s)", code, type(exc).__name__)
    if any(q["fiscal_quarter"] == 4 and q["metrics"].get("diluted_eps") is None
           and q["filing"]["form"] in ("10-K", "10-K/A") for q in history["quarters"]):
        from src.services.us_earnings_exhibit_eps import supplement_filed_quarter_eps
        try:
            return supplement_filed_quarter_eps(history, symbol=code, as_of=cutoff, db_manager=db_manager)
        except Exception as exc:
            logger.warning("Quarterly EPS exhibit unavailable for %s (%s)", code, type(exc).__name__)
    return history
