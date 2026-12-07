"""Point-in-time U.S. quarterly earnings from dated SEC filings and XBRL facts."""

from __future__ import annotations

import gzip
import json
import logging
import re
import time
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from math import isfinite
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from src.services.alpaca_volume_data import alpaca_volume_symbol
from src.storage import DatabaseManager

logger = logging.getLogger(__name__)
_FILING_SNAPSHOTS = Path(__file__).resolve().parents[2] / "resources" / "us_earnings" / "filings"
_FUND_DIRECTORY = Path(__file__).with_name("us_earnings_funds.json.gz")
_MAX_SNAPSHOT_BYTES = 4 * 1024 * 1024
_MAX_FUND_DIRECTORY_BYTES = 512 * 1024
_CONCEPTS = {
    "revenue": ("us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax", "us-gaap:Revenues",
                "us-gaap:SalesRevenueNet", "us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax",
                "us-gaap:RegulatedAndUnregulatedOperatingRevenue", "ifrs-full:Revenue"),
    "net_income": ("us-gaap:NetIncomeLoss", "us-gaap:ProfitLoss", "ifrs-full:ProfitLossAttributableToOwnersOfParent", "ifrs-full:ProfitLoss"),
    "diluted_eps": ("us-gaap:EarningsPerShareDiluted", "ifrs-full:DilutedEarningsLossPerShare"),
    "gross_profit": ("us-gaap:GrossProfit", "ifrs-full:GrossProfit"),
    "operating_cash_flow": ("us-gaap:NetCashProvidedByUsedInOperatingActivities", "ifrs-full:CashFlowsFromUsedInOperatingActivities"),
}
_COST_OF_REVENUE = "us-gaap:CostOfRevenue"
_COST_OF_GOODS_AND_SERVICES = "us-gaap:CostOfGoodsAndServicesSold"
_COST_COMPONENT_SUM = "dsa:CostOfRevenueFromDocumentedComponents"
_COST_COMPONENT_SUM_LEGACY = "dsa:CostOfRevenueFromPriorBusinessCategories"
_QNT_COST = "qnt:CostOfGoodsAndServiceExcludingAmortization"
# These issuers' original consolidated income statements identify these
# specific lines as the full reported cost of revenue at the statement scope.
# The generic goods/services tag can be partial (for example, UNH products).
_COST_BY_CIK = {
    "0001652044": _COST_OF_REVENUE,     # Alphabet
    "0001851003": _COST_OF_REVENUE,     # Zeta Global, before separately stated D&A
    "0001018724": _COST_OF_GOODS_AND_SERVICES,  # Amazon
    "0000820318": _COST_OF_GOODS_AND_SERVICES,  # Coherent
    "0001853868": _COST_OF_REVENUE,     # Fervo Energy
    "0001065280": _COST_OF_REVENUE,     # Netflix
    "0001674101": _COST_OF_GOODS_AND_SERVICES,  # Vertiv
    "0001181412": _COST_OF_REVENUE,     # SpaceX
    "0001133421": _COST_COMPONENT_SUM,  # Northrop Grumman products and services
    "0000101829": _COST_COMPONENT_SUM,  # RTX products and services
    "0001717115": _COST_COMPONENT_SUM,  # Tempus AI diagnostics and data/applications
    "0002110105": _QNT_COST,            # Quantinuum, before separately stated intangible amortization
}
_COST_COMPONENTS = (_COST_COMPONENT_SUM, _COST_COMPONENT_SUM_LEGACY)
_FACT_CONCEPTS = {**_CONCEPTS, "cost_of_revenue": (*dict.fromkeys(_COST_BY_CIK.values()), _COST_COMPONENT_SUM_LEGACY)}
_CONCEPT_PRIORITY = {concept: index for concepts in _FACT_CONCEPTS.values() for index, concept in enumerate(concepts)}
_NEE_CIK = "0000753308"
_NEE_OPERATING_REVENUE = "RegulatedAndUnregulatedOperatingRevenue"
_QNT_CIK = "0002110105"
_QNT_UP_C_REORGANIZATION = date(2026, 6, 4)
_REQUIRED = ("revenue", "net_income", "diluted_eps")
_METRICS = (*_CONCEPTS, "gross_margin_pct")
_PERIOD_LENGTH = {1: (75, 112), 2: (155, 215), 3: (245, 306), 4: (340, 390)}
_ANNUAL_FORMS = frozenset({"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"})
_QUARTERLY_FORMS = frozenset({"10-Q", "10-Q/A"})
_ANNOUNCEMENT_FORMS = frozenset({"8-K", "8-K/A"})
_ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")
_CURRENCY = re.compile(r"([A-Z]{3})(/shares)?")
_ONE_DAY = timedelta(days=1)
_ROWS = 12
_OBSERVED_PERIODS = 24  # Retain source quarters before the visible span for comparisons.
_SEC_TIMEZONE = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class _Filing:
    accession: str
    form: str
    filed: date | None
    accepted_at: datetime
    end: date
    url: str

    def public(self) -> dict[str, Any]:
        return {"accession": self.accession, "form": self.form, "filed": self.filed.isoformat() if self.filed else None,
                "accepted_at": self.accepted_at.isoformat(), "url": self.url}


@dataclass(frozen=True)
class _Fact:
    concept: str
    unit: str
    start: date
    end: date
    value: int | float
    fiscal_year: int | None
    fiscal_quarter: int | None
    filing: _Filing

    @property
    def exact_quarter(self) -> bool:
        return _within(self.start, self.end, 1)


@dataclass(frozen=True)
class _Metric:
    value: int | float
    unit: str
    concepts: tuple[str, ...]
    method: str
    filings: tuple[_Filing, ...]
    source_label: str | None = None

    def sources(self) -> list[dict[str, Any]]:
        label = {"source_label": self.source_label} if self.source_label else {}
        return [{**filing.public(), **label} for filing in self.filings]


@dataclass(frozen=True)
class _Quarter:
    year: int
    number: int
    start: date
    end: date
    currency: str
    filing: _Filing
    metrics: dict[str, _Metric]


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _instant(value: Any) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
        return stamp.astimezone(timezone.utc) if isinstance(stamp, datetime) and stamp.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _number(value: Any) -> int | float | None:
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value):
            return value
    except OverflowError:
        pass
    return None


def _within(start: date, end: date, quarters: int) -> bool:
    lower, upper = _PERIOD_LENGTH[quarters]
    return lower <= (end - start).days + 1 <= upper


def _official_url(value: Any, cik: str, accession: str) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        target = urlsplit(value)
    except ValueError:
        return None
    prefix = f"/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"
    if target.scheme == "https" and target.netloc == "www.sec.gov" and target.path.startswith(prefix) and not target.query and not target.fragment:
        filename = target.path.removeprefix(prefix)
        if re.fullmatch(r"[A-Za-z0-9_.-]+\.html?", filename, re.IGNORECASE):
            return value
    return None


def _filings(raw: Any, cik: str, cutoff: datetime, *, announcements: bool = False) -> dict[str, _Filing]:
    unique: dict[str, _Filing | None] = {}
    forms = _ANNOUNCEMENT_FORMS if announcements else _QUARTERLY_FORMS | _ANNUAL_FORMS
    local_cutoff = cutoff.astimezone(_SEC_TIMEZONE).date()
    for value in raw if isinstance(raw, list) else ():
        item = _map(value)
        accession, form = item.get("accession"), item.get("form")
        if not isinstance(accession, str) or not _ACCESSION.fullmatch(accession) or not isinstance(form, str) or form not in forms:
            continue
        if announcements and not _has_results_item(item.get("items")):
            continue
        accepted, end, filed = _instant(item.get("accepted_at")), _date(item.get("report_date")), _date(item.get("filed"))
        url = _official_url(item.get("url"), cik, accession)
        if accepted is None or accepted > cutoff or url is None or (filed is not None and filed > local_cutoff):
            continue
        if not announcements and (end is None or end > accepted.date()):
            continue
        filing = _Filing(accession, form, filed, accepted, end or accepted.date(), url)
        if unique.setdefault(accession, filing) != filing:
            unique[accession] = None
    return {accession: filing for accession, filing in unique.items() if filing is not None}


def _has_results_item(items: Any) -> bool:
    if isinstance(items, str):
        return "2.02" in re.split(r"[,;\s]+", items)
    return isinstance(items, list) and "2.02" in items


def _fiscal_period(item: Mapping[str, Any], filing: _Filing) -> tuple[int | None, int | None]:
    year, period = item.get("fy"), item.get("fp")
    if type(year) is not int or not filing.end.year - 1 <= year <= filing.end.year + 2:
        return None, None
    if filing.form in _ANNUAL_FORMS and period == "FY":
        return year, 4
    if filing.form in _QUARTERLY_FORMS and period in ("Q1", "Q2", "Q3"):
        return year, int(period[1:])
    return None, None


def _facts(raw: Any, filings: Mapping[str, _Filing], cik: str) -> list[_Fact]:
    namespaces = _map(_map(raw).get("facts"))
    unique: dict[tuple, _Fact | None] = {}
    for metric, concepts in _FACT_CONCEPTS.items():
        if metric == "cost_of_revenue":
            concepts = (_COST_BY_CIK[cik],) if cik in _COST_BY_CIK else ()
            if cik == "0001717115":
                concepts = _COST_COMPONENTS
        if metric == "revenue" and cik == _NEE_CIK:
            # The NEE consolidated income statement tags total operating revenue
            # separately from the narrower revenue from contracts in its notes.
            concepts = (f"us-gaap:{_NEE_OPERATING_REVENUE}",)
        if metric == "net_income" and cik == _QNT_CIK:
            # Its parent-only attribution starts partway through the IPO
            # quarter, and omits material noncontrolling interests thereafter.
            concepts = ("us-gaap:ProfitLoss",)
        for concept in concepts:
            namespace, tag = concept.split(":", 1)
            units = _map(_map(_map(namespaces.get(namespace)).get(tag)).get("units"))
            for unit, entries in units.items():
                match = _CURRENCY.fullmatch(unit) if isinstance(unit, str) else None
                if not match or bool(match.group(2)) != (metric == "diluted_eps") or not isinstance(entries, list):
                    continue
                for value in entries:
                    item = _map(value)
                    accession = item.get("accn")
                    filing = filings.get(accession) if isinstance(accession, str) else None
                    if filing is None or item.get("form") != filing.form:
                        continue
                    start, end = _date(item.get("start")), _date(item.get("end"))
                    amount = _number(item.get("val"))
                    if start is None or end is None or not start <= end <= filing.end or amount is None:
                        continue
                    if end != filing.end and metric != "diluted_eps":
                        continue  # Later comparative disclosures never rewrite older as-filed results.
                    fiscal_year, quarter = _fiscal_period(item, filing)
                    point = _Fact(concept, unit, start, end, amount, fiscal_year, quarter, filing)
                    key = (accession, concept, unit, start, end)
                    if unique.setdefault(key, point) != point:
                        unique[key] = None
    return [item for item in unique.values() if item is not None]


def _quarter_index(year: int, quarter: int) -> int:
    return year * 4 + quarter


def _prior_number(year: int, quarter: int) -> tuple[int, int]:
    return (year, quarter - 1) if quarter > 1 else (year - 1, 4)


def _reconcile_fiscal_years(facts: list[_Fact]) -> list[_Fact]:
    """Use a complete, already-filed fiscal year to disambiguate a reused quarter label."""
    annual_ends: dict[int, dict[date, datetime]] = defaultdict(dict)
    quarter_ends: dict[tuple[int, int], set[date]] = defaultdict(set)
    for point in facts:
        year, quarter = point.fiscal_year, point.fiscal_quarter
        if year is None or quarter is None or point.end != point.filing.end:
            continue
        if quarter == 4 and point.filing.form in _ANNUAL_FORMS and _within(point.start, point.end, 4):
            end = point.end
            previous = annual_ends[year].get(end, point.filing.accepted_at)
            annual_ends[year][end] = min(previous, point.filing.accepted_at)
        elif quarter < 4:
            quarter_ends[year, quarter].add(point.end)

    corrections: set[tuple[str, int, int]] = set()
    for point in facts:
        year, quarter = point.fiscal_year, point.fiscal_quarter
        if (year is None or quarter is None or quarter == 4 or point.end != point.filing.end
                or len(quarter_ends[year, quarter]) < 2 or not _within(point.start, point.end, quarter)):
            continue
        # A mislabeled Q1 starts on the day after the preceding annual close.
        # For Q2/Q3, require the actual year-to-date context with that same start.
        # The original SEC form, dates, values and link remain unchanged.
        prior_ends = annual_ends.get(year, {})
        if len(prior_ends) != 1:
            continue
        end, accepted_at = next(iter(prior_ends.items()))
        if point.start == end + _ONE_DAY and accepted_at <= point.filing.accepted_at:
            corrections.add((point.filing.accession, year, quarter))
    return [
        replace(point, fiscal_year=point.fiscal_year + 1)
        if point.fiscal_year is not None and (point.filing.accession, point.fiscal_year, point.fiscal_quarter) in corrections
        else point for point in facts
    ]


def _accounting_basis(metrics: Mapping[str, _Metric]) -> str | None:
    namespaces = {concept.split(":", 1)[0] for metric in metrics.values() for concept in metric.concepts}
    if namespaces == {"us-gaap"}:
        return "us_gaap"
    if namespaces == {"ifrs-full"}:
        return "ifrs"
    return None


def _selection(candidates: list[tuple[_Metric, _Fact]], currency: str | None) -> _Metric | None:
    allowed = [(item, fact) for item, fact in candidates if currency is None or item.unit.split("/", 1)[0] == currency]
    if not allowed:
        return None

    def preference(pair: tuple[_Metric, _Fact]) -> tuple[bool, datetime, int]:
        metric, fact = pair
        return metric.method == "reported", fact.filing.accepted_at, -_CONCEPT_PRIORITY[fact.concept]

    best = max(allowed, key=preference)
    tied = [metric for metric, fact in allowed if preference((metric, fact)) == preference(best)]
    return best[0] if all(item == best[0] for item in tied) else None


def _metric_candidates(
    metric: str, facts: list[_Fact], previous: list[_Fact], start: date, quarter: int,
) -> list[tuple[_Metric, _Fact]]:
    result = []
    for point in facts:
        if point.concept not in _FACT_CONCEPTS[metric]:
            continue
        if point.start == start and point.exact_quarter:
            result.append((_Metric(point.value, point.unit, (point.concept,), "reported", (point.filing,)), point))
            continue
        if metric == "diluted_eps" or quarter == 1 or not _within(point.start, point.end, quarter):
            continue
        matches = [old for old in previous if (
            (old.concept, old.unit, old.start) == (point.concept, point.unit, point.start)
            and old.end + _ONE_DAY == start and _within(old.start, old.end, quarter - 1)
            and old.filing.accepted_at <= point.filing.accepted_at
        )]
        if prefix := max(matches, key=lambda old: old.filing.accepted_at, default=None):
            total = _number(point.value - prefix.value)
            if total is not None:
                result.append((_Metric(total, point.unit, (point.concept,), "annual_less_ytd" if quarter == 4 else "ytd_difference",
                                       (point.filing, prefix.filing)), point))
    return result


def _gross_from_cost(revenue: _Metric, costs: list[tuple[_Metric, _Fact]], cik: str) -> _Metric | None:
    eligible = [pair for pair in costs if pair[0].unit == revenue.unit and pair[0].filings == revenue.filings]
    cost = _selection(eligible, revenue.unit)
    if cost is None or cost.value < 0 or (value := _number(revenue.value - cost.value)) is None:
        return None
    label = "Reported revenue less cost of revenue"
    if cost.concepts[0] in _COST_COMPONENTS:
        label += " (sum of the disclosed statement cost categories)"
    if cik == "0001851003":
        label += " (before separately reported depreciation and amortization)"
    if cost.concepts == (_QNT_COST,):
        label += " (before separately reported acquired-intangible amortization)"
    # Component aggregation and the Quantinuum extension are from this issuer's
    # US GAAP statement, but their facts are not recognized taxonomy tags.
    primary_concepts = tuple(_COST_OF_GOODS_AND_SERVICES if name in (*_COST_COMPONENTS, _QNT_COST) else name
                             for name in cost.concepts)
    return _Metric(value, revenue.unit, revenue.concepts + primary_concepts, "revenue_less_cost", revenue.filings, label)


def _quarter(
    identity: tuple[int, int, date], facts: list[_Fact], previous: list[_Fact], *, cik: str,
) -> _Quarter | None:
    year, quarter, end = identity
    starts = {point.start for point in facts if point.exact_quarter}
    adjacent = {point.end + _ONE_DAY for point in previous if _within(point.end + _ONE_DAY, end, 1)}
    if len(adjacent) == 1:
        start = adjacent.pop()
    elif len(starts) == 1:
        start = starts.pop()
    else:
        return None

    currency = None
    metrics = {}
    for name in _CONCEPTS:
        candidates = _metric_candidates(name, facts, previous, start, quarter)
        if selected := _selection(candidates, currency):
            currency = selected.unit.split("/", 1)[0]
            metrics[name] = selected
    if currency is None:
        return None
    revenue, gross = metrics.get("revenue"), metrics.get("gross_profit")
    if revenue and gross is None and cik in _COST_BY_CIK:
        # Avoid pairing a statement cost with a narrower consolidated revenue
        # disclosure in notes from the same filing.
        editions = _metric_candidates("revenue", facts, previous, start, quarter)
        if all(item.value == revenue.value for item, _ in editions if (item.unit, item.filings) == (revenue.unit, revenue.filings)):
            if gross := _gross_from_cost(revenue, _metric_candidates("cost_of_revenue", facts, previous, start, quarter), cik):
                metrics["gross_profit"] = gross
    if revenue and gross and revenue.value > 0 and revenue.filings == gross.filings:
        margin = _number(gross.value / revenue.value * 100)
        if margin is not None:
            metrics["gross_margin_pct"] = _Metric(margin, "percent", revenue.concepts + gross.concepts, "derived_ratio",
                                                  revenue.filings, gross.source_label)
    return _Quarter(year, quarter, start, end, currency, max((metric.filings[0] for metric in metrics.values()),
                                                          key=lambda filing: filing.accepted_at), metrics)


def _compare(
    current: _Quarter, previous: _Quarter | None, *, yoy: bool, eps_proof: dict[tuple, int | float], cik: str,
) -> dict[str, Any]:
    if previous is None or previous.currency != current.currency:
        return {}
    if abs((current.end - current.start).days - (previous.end - previous.start).days) > 8:
        return {}
    dates_match = 350 <= (current.end - previous.end).days <= 380 if yoy else previous.end + _ONE_DAY == current.start
    if not dates_match:
        return {}
    result = {}
    for name, metric in current.metrics.items():
        if name == "net_income" and cik == _QNT_CIK and previous.start < _QNT_UP_C_REORGANIZATION <= current.start:
            continue
        base = previous.metrics.get(name)
        if base is None or (metric.unit, metric.concepts) != (base.unit, base.concepts):
            continue
        if name == "diluted_eps":
            key = (metric.filings[0].accession, metric.concepts[0], metric.unit, previous.start, previous.end)
            if eps_proof.get(key) != base.value:
                continue  # A later same-filing comparative proves EPS share/split comparability.
        delta = _number(metric.value - base.value)
        if delta is None:
            continue
        turn = None
        if name in ("net_income", "diluted_eps"):
            if base.value < 0 < metric.value:
                turn = "loss_to_profit"
            elif base.value > 0 > metric.value:
                turn = "profit_to_loss"
        change = _number(delta / base.value * 100) if base.value > 0 and turn is None and name != "gross_margin_pct" else None
        result[name] = {"previous": base.value, "current": metric.value, "delta": delta, "change_pct": change,
                        "turn": turn, "previous_period_end": previous.end.isoformat()}
    return result


def _newer_periodic_filing(filings: Mapping[str, _Filing], end: date | None) -> dict[str, Any] | None:
    newest = max((filing for filing in filings.values() if end is None or filing.end > end),
                 key=lambda filing: (filing.end, filing.accepted_at), default=None)
    return {**newest.public(), "period_end": newest.end.isoformat()} if newest else None


def _fact_key(point: _Fact) -> tuple:
    return point.filing.accession, point.concept, point.unit, point.start, point.end


def normalize_quarterly_earnings(
    symbol: str, source: Mapping[str, Any], *, as_of: datetime, inline_facts: tuple[Mapping, ...] = (),
) -> dict[str, Any]:
    cutoff = _instant(as_of)
    if cutoff is None:
        return _empty(symbol, None, "invalid_as_of")
    cik = source.get("cik")
    result = _empty(symbol, cutoff, "no_verified_quarters")
    if (quality := source.get("source_quality")) in ("fresh", "stale", "unavailable"):
        result["source_quality"] = quality
    if source.get("reason") == "stale_source":
        result["source_quality"] = "stale"
    if fetched := _instant(source.get("source_fetched_at") or source.get("fetched_at")):
        result["source_fetched_at"] = fetched.isoformat()
    if source.get("reason") == "fund_not_applicable":
        return {**result, "reason": "fund_not_applicable"}
    if not isinstance(cik, str) or not re.fullmatch(r"[0-9]{10}", cik) or not int(cik):
        return {**result, "reason": "source_pending" if source.get("reason") == "provider_pending" else "source_unavailable"}
    result["cik"] = cik
    raw_filings, raw_facts = source.get("filings"), source.get("facts")
    filings = _filings(raw_filings, cik, cutoff)
    result["newer_periodic_filing"] = _newer_periodic_filing(filings, None)
    published_through = max((filing.accepted_at for filing in filings.values()), default=None)
    announcements = sorted(_filings(raw_filings, cik, cutoff, announcements=True).values(), key=lambda item: item.accepted_at, reverse=True)
    result["recent_announcements"] = [item.public() for item in announcements if published_through is None or item.accepted_at > published_through][:2]
    facts_cik = _map(raw_facts).get("cik")
    if facts_cik is not None and (not str(facts_cik).isascii() or not str(facts_cik).isdigit() or int(facts_cik) != int(cik)):
        return {**result, "reason": "source_unavailable"}
    facts = _facts(raw_facts, filings, cik)
    for edition in inline_facts:
        if edition.get("cik") == cik:
            recovered = {_fact_key(point): point for point in _facts(edition, filings, cik)}
            for point in facts:
                recovered.pop(_fact_key(point), None)  # CompanyFacts stays authoritative for an existing context.
            facts.extend(recovered.values())
    facts = _reconcile_fiscal_years(facts)
    if not facts and source.get("reason") == "provider_pending":
        return {**result, "reason": "source_pending"}
    if not facts and (not raw_facts or not raw_filings):
        return {**result, "reason": "source_unavailable"}

    groups: dict[tuple[int, int, date], list[_Fact]] = defaultdict(list)
    eps_proof = {}
    for point in facts:
        if point.end == point.filing.end and point.fiscal_year is not None and point.fiscal_quarter is not None:
            groups[point.fiscal_year, point.fiscal_quarter, point.end].append(point)
        elif point.concept in _CONCEPTS["diluted_eps"] and point.exact_quarter:
            eps_proof[point.filing.accession, point.concept, point.unit, point.start, point.end] = point.value

    groups = dict(sorted(groups.items(), key=lambda pair: pair[0][2], reverse=True)[:_OBSERVED_PERIODS])
    identities: dict[tuple[int, int], list[tuple[int, int, date]]] = defaultdict(list)
    for year, quarter, end in groups:
        identities[year, quarter].append((year, quarter, end))
    quarters = {}
    for year, quarter, end in groups:
        if len(identities[year, quarter]) != 1:
            continue  # Conflicting report dates can't establish a single fiscal quarter.
        identity = year, quarter, end
        previous = identities.get(_prior_number(year, quarter), ())
        prior_facts = groups[previous[0]] if len(previous) == 1 else []
        if row := _quarter(identity, groups[identity], prior_facts, cik=cik):
            quarters[year, quarter] = row

    if not quarters:
        return result
    latest = next(iter(quarters.values()))
    latest_index = _quarter_index(latest.year, latest.number)
    shown = [row for row in quarters.values() if 0 <= latest_index - _quarter_index(row.year, row.number) < _ROWS]
    result["newer_periodic_filing"] = _newer_periodic_filing(filings, shown[0].end)
    result["quarters"] = [{
        "period_start": row.start.isoformat(), "period_end": row.end.isoformat(), "fiscal_year": row.year, "fiscal_quarter": row.number,
        "filing": row.filing.public(), "currency": row.currency, "accounting_basis": _accounting_basis(row.metrics),
        "metrics": {name: row.metrics[name].value if name in row.metrics else None for name in _METRICS},
        "metric_methods": {name: metric.method for name, metric in row.metrics.items()},
        "metric_filings": {name: metric.sources() for name, metric in row.metrics.items()},
        "comparisons": {
            "yoy": _compare(row, quarters.get((row.year - 1, row.number)), yoy=True, eps_proof=eps_proof, cik=cik),
            "qoq": _compare(row, quarters.get(_prior_number(row.year, row.number)), yoy=False, eps_proof=eps_proof, cik=cik),
        },
    } for row in shown]
    contiguous = all(_prior_number(new.year, new.number) == (old.year, old.number) for new, old in zip(shown, shown[1:]))
    reason = "limited_quarter_coverage" if len(shown) < _ROWS or not contiguous else (
        "incomplete_metrics" if any(name not in row.metrics for row in shown for name in _REQUIRED) else None
    )
    result["coverage_reason"] = reason
    if result["source_quality"] == "stale":
        reason = "stale_source"
    return {**result, "status": "partial" if reason else "available", "reason": reason}


def _empty(symbol: str, as_of: datetime | None, reason: str) -> dict[str, Any]:
    return {"symbol": symbol, "cik": None, "source": "sec_edgar", "status": "unavailable", "reason": reason,
            "as_of": as_of.isoformat() if as_of is not None else None, "quarters": [], "recent_announcements": [],
            "source_quality": None, "source_fetched_at": None, "coverage_reason": None, "newer_periodic_filing": None}


@lru_cache(maxsize=1)
def _fund_symbols() -> frozenset[str]:
    try:
        with gzip.open(_FUND_DIRECTORY, "rb") as handle:
            raw = handle.read(_MAX_FUND_DIRECTORY_BYTES + 1)
        if len(raw) > _MAX_FUND_DIRECTORY_BYTES:
            return frozenset()
        payload = _map(json.loads(raw))
        symbols = payload.get("symbols")
        if not isinstance(symbols, list):
            return frozenset()
        return frozenset(symbol for symbol in symbols if isinstance(symbol, str) and re.fullmatch(r"[A-Z]{1,5}(?:\.[A-Z])?", symbol))
    except (ValueError, OSError, EOFError, RecursionError):
        return frozenset()


def _verified_snapshot(symbol: str, live: Mapping[str, Any], now: datetime) -> dict | None:
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,15}", symbol):
        return None
    try:
        with gzip.open(_FILING_SNAPSHOTS / f"{symbol}.json.gz", "rb") as handle:
            raw = handle.read(_MAX_SNAPSHOT_BYTES + 1)
        if len(raw) > _MAX_SNAPSHOT_BYTES:
            return None
        snapshot = json.loads(raw)
    except FileNotFoundError:
        return None
    except (ValueError, OSError, EOFError, RecursionError) as exc:
        logger.warning("SEC filing snapshot for %s could not be read (%s)", symbol, type(exc).__name__)
        return None

    if not isinstance(snapshot, dict) or snapshot.get("snapshot_schema_version") != 1:
        return None
    observed = _instant(snapshot.get("source_fetched_at"))
    if (snapshot.get("symbol") != symbol or snapshot.get("source") != "sec_edgar"
            or (live.get("cik") and snapshot.get("cik") != live["cik"])
            or not observed or observed > now):
        return None
    # The cached evidence keeps its true observation time. Every SEC acceptance
    # and financial period is filtered again for the requested report cutoff.
    return {**snapshot, "source_quality": "stale", "reason": "stale_source"}


def _latest_quarter_end(result: Mapping[str, Any]) -> date | None:
    return _date(result["quarters"][0]["period_end"]) if result["quarters"] else None


def _archived_periodic_eps(snapshot: Mapping[str, Any] | None, history: Mapping[str, Any]) -> tuple[Mapping, ...]:
    """Recover directly disclosed diluted EPS from the same original filing."""
    if not snapshot or not history.get("cik") or snapshot.get("cik") != history["cik"]:
        return ()
    available = _map(snapshot.get("collector")).get("periodic_sources")
    if not isinstance(available, list):
        return ()
    observed = {
        (item.get("url"), _instant(item.get("accepted_at"))) for item in available
        if isinstance(item, dict) and isinstance(item.get("url"), str)
        and isinstance(item.get("sha256"), str) and re.fullmatch(r"[a-f0-9]{64}", item["sha256"])
    }
    missing = {
        (quarter["filing"]["accession"], quarter["period_start"], quarter["period_end"], f"{quarter['currency']}/shares")
        for quarter in history["quarters"] if quarter["metrics"].get("diluted_eps") is None
        and (quarter["filing"]["url"], _instant(quarter["filing"]["accepted_at"])) in observed
    }
    if not missing:
        return ()
    registered = _map(_map(snapshot.get("facts")).get("facts"))
    recovered: dict[str, Any] = {}
    for concept in _CONCEPTS["diluted_eps"]:
        namespace, tag = concept.split(":", 1)
        units = _map(_map(_map(registered.get(namespace)).get(tag)).get("units"))
        for unit, values in units.items():
            rows = [item for item in values if isinstance(item, dict) and isinstance(item.get("accn"), str)
                    and isinstance(item.get("start"), str) and isinstance(item.get("end"), str)
                    and (item["accn"], item["start"], item["end"], unit) in missing] if isinstance(values, list) else []
            if rows:
                recovered.setdefault(namespace, {}).setdefault(tag, {}).setdefault("units", {})[unit] = rows
    return ({"cik": history["cik"], "facts": recovered},) if recovered else ()


def _archived_cost_facts(snapshot: Mapping[str, Any] | None, history: Mapping[str, Any]) -> tuple[Mapping, ...]:
    cik = history.get("cik")
    if not snapshot or snapshot.get("cik") != cik or (cost := _COST_BY_CIK.get(cik)) is None:
        return ()
    records = _map(_map(snapshot.get("facts")).get("facts"))
    recovered: dict[str, Any] = {}
    for concept in (_COST_COMPONENTS if cost in _COST_COMPONENTS else (cost,)):
        namespace, tag = concept.split(":", 1)
        if units := _map(_map(records.get(namespace)).get(tag)):
            recovered.setdefault(namespace, {})[tag] = units
    # Normalization still requires the matching live SEC filing accession,
    # exact quarter context, and date-aware acceptance evidence for each leg.
    return ({"cik": cik, "facts": recovered},) if recovered else ()


def _latest_quarter_has_missing_metrics(result: Mapping[str, Any]) -> bool:
    if not result["quarters"]:
        return False
    quarter = result["quarters"][0]
    return quarter["filing"]["form"] in _QUARTERLY_FORMS and any(quarter["metrics"].get(name) is None for name in _REQUIRED)


def _latest_quarter_needs_inline_cost(result: Mapping[str, Any]) -> bool:
    return (_COST_BY_CIK.get(result.get("cik")) in (*_COST_COMPONENTS, _QNT_COST) and bool(result["quarters"])
            and result["quarters"][0]["metrics"]["gross_profit"] is None)


def _recovered_core_metrics(current: Mapping[str, Any], recovered: Mapping[str, Any]) -> bool:
    if not current["quarters"] or not recovered["quarters"]:
        return False
    original, supplement = current["quarters"][0], recovered["quarters"][0]
    if original["filing"]["accession"] != supplement["filing"]["accession"] or any(
        original.get(key) != supplement.get(key) for key in ("period_start", "period_end", "currency", "accounting_basis")
    ):
        return False
    a, b = original["metrics"], supplement["metrics"]
    return all(b.get(name) == value for name, value in a.items() if value is not None) and any(
        a.get(name) is None and b.get(name) is not None for name in _REQUIRED
    )


def _recover_newer_periodic_facts(
    code: str, source: Mapping[str, Any], current: dict, *, cutoff: datetime, db_manager: DatabaseManager | None,
    inline_facts: tuple[Mapping, ...] = (),
) -> dict:
    from src.services.us_periodic_inline import read_periodic_filing_facts

    cik = current["cik"]
    end = _latest_quarter_end(current)
    missing_latest = _latest_quarter_has_missing_metrics(current) or _latest_quarter_needs_inline_cost(current)
    by_period = {}
    for filing in _filings(source.get("filings"), cik, cutoff).values():
        previous = by_period.get(filing.end)
        if (end is None or filing.end > end or (missing_latest and filing.end == end)) and (
            previous is None or filing.accepted_at > previous.accepted_at
        ):
            by_period[filing.end] = filing
    dates = sorted(by_period, reverse=True)[:2]
    deadline = time.monotonic() + 3.0
    editions = tuple(edition for date_key in dates if (edition := read_periodic_filing_facts(
        cik, by_period[date_key], db_manager=db_manager, deadline=deadline,
    )))
    return normalize_quarterly_earnings(code, source, as_of=cutoff, inline_facts=editions + inline_facts) if editions else current


def load_quarterly_earnings(
    symbol: str, *, as_of: datetime | None = None, db_manager: DatabaseManager | None = None,
    filing_source: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Load verified SEC quarters within the latest twelve fiscal slots at the cutoff."""
    from src.services.us_filing_source import get_filing_source

    now = datetime.now(timezone.utc)
    cutoff = _instant(as_of) if as_of is not None else now
    if cutoff is None or cutoff > now:
        return _empty(symbol, cutoff, "invalid_as_of")
    code = alpaca_volume_symbol(symbol)
    if code is None:
        return _empty(symbol, cutoff, "invalid_symbol")
    if code in _fund_symbols():
        return _empty(code, cutoff, "fund_not_applicable")
    snapshot = None
    inline_facts = ()
    try:
        source = filing_source if filing_source is not None else get_filing_source(code, db_manager=db_manager)
        if code == "NEE" and source.get("cik") == _NEE_CIK:
            snapshot = _verified_snapshot(code, source, now)
            if snapshot:
                # Preserve exact older statement values if a live CompanyFacts
                # response includes only the narrower notes. Normalization still
                # requires the matching original accession and acceptance time.
                gaap = _map(_map(_map(snapshot.get("facts")).get("facts")).get("us-gaap"))
                if revenue := _map(gaap.get(_NEE_OPERATING_REVENUE)):
                    inline_facts = ({"cik": _NEE_CIK, "facts": {"us-gaap": {_NEE_OPERATING_REVENUE: revenue}}},)
        latest = normalize_quarterly_earnings(code, source, as_of=cutoff, inline_facts=inline_facts)
        if any(quarter["metrics"].get("diluted_eps") is None for quarter in latest["quarters"]):
            snapshot = snapshot or _verified_snapshot(code, source, now)
            if archived := _archived_periodic_eps(snapshot, latest):
                inline_facts += archived
                latest = normalize_quarterly_earnings(code, source, as_of=cutoff, inline_facts=inline_facts)
        if latest.get("cik") in _COST_BY_CIK and any(quarter["metrics"]["gross_profit"] is None for quarter in latest["quarters"]):
            snapshot = snapshot or _verified_snapshot(code, source, now)
            if archived := _archived_cost_facts(snapshot, latest):
                inline_facts += archived
                latest = normalize_quarterly_earnings(code, source, as_of=cutoff, inline_facts=inline_facts)
    except Exception as exc:
        logger.warning("Quarterly SEC evidence unavailable for %s (%s)", code, type(exc).__name__)
        source = {}
        latest = _empty(code, cutoff, "source_unavailable")
    if source.get("reason") in {"issuer_mismatch", "unsupported_asset", "symbol_not_found", "fund_not_applicable"}:
        return latest
    if source.get("source_quality") == "fresh" and (latest["newer_periodic_filing"] or _latest_quarter_has_missing_metrics(latest)
                                                  or _latest_quarter_needs_inline_cost(latest)):
        try:
            latest = _recover_newer_periodic_facts(code, source, latest, cutoff=cutoff, db_manager=db_manager,
                                                   inline_facts=inline_facts)
        except Exception as exc:
            logger.warning("SEC inline XBRL evidence unavailable for %s (%s)", code, type(exc).__name__)
    live_end = _latest_quarter_end(latest)
    if (live_end is not None and latest["source_quality"] != "stale" and not latest["newer_periodic_filing"]
            and not _latest_quarter_has_missing_metrics(latest)):
        # Some accepted filings are visible in EDGAR before CompanyFacts has
        # their consolidated facts. The older available quarters do not prove
        # coverage of the newest known filing.
        return latest
    snapshot = snapshot or _verified_snapshot(code, source, now)
    if snapshot:
        verified = normalize_quarterly_earnings(code, snapshot, as_of=cutoff)
        recovered_end = _latest_quarter_end(verified)
        if live_end is not None and (recovered_end is None or recovered_end < live_end or (
            recovered_end == live_end and not _recovered_core_metrics(latest, verified)
        )):
            return latest
        if verified["quarters"] or verified["recent_announcements"]:
            notice = latest["newer_periodic_filing"]
            notice_end = _date(notice["period_end"]) if notice else None
            bundled_notice = verified["newer_periodic_filing"]
            bundled_notice_end = _date(bundled_notice["period_end"]) if bundled_notice else None
            if notice_end is not None and (recovered_end is None or notice_end > recovered_end) and (
                bundled_notice_end is None or notice_end > bundled_notice_end
            ):
                verified["newer_periodic_filing"] = notice
            if latest["recent_announcements"] and latest["cik"] == verified["cik"]:
                # An 8-K may be available online even when CompanyFacts is down.
                # Keep separately dated notices newer than the recovered periodic filing.
                filings = verified["quarters"]
                threshold = _instant(filings[0]["filing"]["accepted_at"]) if filings else None
                notices = {row["accession"]: row for row in verified["recent_announcements"]}
                for row in latest["recent_announcements"]:
                    if (accepted := _instant(row["accepted_at"])) and (not threshold or accepted > threshold):
                        notices[row["accession"]] = row
                verified["recent_announcements"] = sorted(
                    notices.values(), key=lambda row: row["accepted_at"], reverse=True,
                )[:2]
            return verified
    return latest
