"""Read consolidated period facts from the accepted SEC inline XBRL document."""

from __future__ import annotations

import re
import time
from decimal import Decimal
from typing import Any

from lxml import etree, html

from src.services.us_filing_source import _cache_path, _cached, _request
from src.services.us_quarterly_earnings import (
    _CONCEPTS, _COST_COMPONENT_SUM, _COST_COMPONENT_SUM_LEGACY, _COST_OF_GOODS_AND_SERVICES,
    _FACT_CONCEPTS, _QNT_CIK, _Filing, _date, _within,
)

_BODY_LIMIT = 12 * 1024 * 1024
_CURRENCY = re.compile(r"iso4217:([A-Z]{3})", re.IGNORECASE)
_NUMBER = re.compile(r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?")
_METRICS = frozenset(tag for concepts in _FACT_CONCEPTS.values() for tag in concepts)
_PRODUCT_AND_SERVICE = frozenset({"us-gaap:ProductMember", "us-gaap:ServiceMember"})
_COST_BREAKDOWNS = {
    "0001133421": {_PRODUCT_AND_SERVICE: _COST_COMPONENT_SUM},
    "0000101829": {_PRODUCT_AND_SERVICE: _COST_COMPONENT_SUM},
    "0001717115": {
        frozenset({"tem:DiagnosticsMember", "tem:DataAndApplicationsMember"}): _COST_COMPONENT_SUM,
        frozenset({"tem:GenomicMember", "tem:DataAndServicesMember"}): _COST_COMPONENT_SUM_LEGACY,
    },
}


def _units(document):
    result = {}
    for element in document.iter("xbrli:unit"):
        measures = [value.text_content().strip() for value in element.iter("xbrli:measure")]
        if len(measures) not in (1, 2) or not (match := _CURRENCY.fullmatch(measures[0])):
            continue
        if len(measures) == 2 and measures[1].lower() != "xbrli:shares":
            continue
        result[element.get("id")] = match.group(1).upper() + ("/shares" if len(measures) == 2 else "")
    return result


def _statement_contexts(document, cik):
    result = {}
    for context in document.iter("xbrli:context"):
        identifiers = list(context.iter("xbrli:identifier"))
        if len(identifiers) != 1 or identifiers[0].text_content().strip().zfill(10) != cik:
            continue
        start = next((_date(value.text_content().strip()) for value in context.iter("xbrli:startdate")), None)
        end = next((_date(value.text_content().strip()) for value in context.iter("xbrli:enddate")), None)
        if start is None or end is None or start > end:
            continue
        dimensions = [element for element in context.iter() if element.tag in {"xbrli:segment", "xbrli:scenario"}]
        if not dimensions:
            result[context.get("id")] = start, end, None
        elif len(dimensions) == 1 and dimensions[0].tag == "xbrli:segment" and len(dimensions[0]) == 1:
            part = dimensions[0][0]
            if part.tag == "xbrldi:explicitmember" and part.get("dimension") == "srt:ProductOrServiceAxis":
                result[context.get("id")] = start, end, part.text_content().strip()
    return result


def _reported_tag(element):
    tag = element.get("name")
    if tag == "us-gaap:EarningsPerShareBasic":
        # Some issuers tag the single printed basic-and-diluted line only as
        # Basic in iXBRL. Its label must explicitly attest both measures.
        labels = element.xpath("ancestor::tr[1]/*[self::td or self::th][1]")
        label = " ".join(labels[0].text_content().split()).casefold().removesuffix(":") if labels else ""
        if re.fullmatch(r"basic and diluted (?:net )?(?:loss|income|earnings) per share", label):
            return "us-gaap:EarningsPerShareDiluted"
    return tag


def _exact_value(element) -> Decimal | None:
    scale, sign = element.get("scale", "0"), element.get("sign", "")
    number = element.text_content().strip()
    notation = element.get("format", "").split(":")[-1].replace("-", "")
    if (not _NUMBER.fullmatch(number) or scale not in {"0", "3", "6", "9"} or sign not in {"", "-"}
            or notation not in {"", "numdotdecimal"}):
        return None
    return Decimal(sign + number.replace(",", "")) * 10 ** int(scale)


def _cost_component_totals(document, cik, contexts, units, end):
    breakdowns = _COST_BREAKDOWNS.get(cik)
    if not breakdowns:
        return {}
    totals = {}
    revenue = set(_CONCEPTS["revenue"])
    income = set(_CONCEPTS["net_income"])
    for table in document.xpath("//table")[:160]:
        by_period = {}
        for item in table.iter("ix:nonfraction"):
            tag, context_id = item.get("name"), item.get("contextref")
            context, unit = contexts.get(context_id), units.get(item.get("unitref"))
            if not context or context[1] != end or not unit or unit.endswith("/shares"):
                continue
            if tag not in revenue and tag not in income and tag != _COST_OF_GOODS_AND_SERVICES:
                continue
            start, finish, member = context
            amount = _exact_value(item)
            if amount is None:
                continue
            by_period.setdefault((unit, start, finish), {}).setdefault((tag, member), set()).add(amount)
        for (unit, start, finish), points in by_period.items():
            if not any(tag in income and member is None for tag, member in points):
                continue  # Revenue and cost must come from the consolidated income statement.
            costs = {member: amounts for (tag, member), amounts in points.items()
                     if tag == _COST_OF_GOODS_AND_SERVICES and member is not None}
            if not (result_tag := breakdowns.get(frozenset(costs))) or any(len(amounts) != 1 for amounts in costs.values()):
                continue
            if any((tag, None) in points for tag in (_COST_OF_GOODS_AND_SERVICES, "us-gaap:CostOfRevenue")):
                continue  # The regular exact total takes precedence when published.
            for tag in revenue:
                whole = points.get((tag, None), set())
                parts = {member: amounts for (name, member), amounts in points.items() if name == tag and member is not None}
                if (len(whole) != 1 or parts.keys() != costs.keys() or any(len(part) != 1 for part in parts.values())
                        or sum(next(iter(values)) for values in parts.values()) != next(iter(whole))):
                    continue
                value = sum(next(iter(amounts)) for amounts in costs.values())
                totals.setdefault((result_tag, unit, start, finish), set()).add(value)
    return totals


def filing_facts(body, cik, filing):
    """Read only same-issuer duration contexts and standard currency numeric tags."""
    document = html.fromstring(body)
    units, statements = _units(document), _statement_contexts(document, cik)
    contexts = {key: (start, end) for key, (start, end, member) in statements.items() if member is None}
    focus = {}
    for element in document.iter("ix:nonnumeric"):
        name = element.get("name")
        if name in ("dei:DocumentFiscalYearFocus", "dei:DocumentFiscalPeriodFocus") and (
            (period := contexts.get(element.get("contextref"))) and period[1] == filing.end
        ):
            focus.setdefault(name, set()).add(element.text_content().strip())
    years = focus.get("dei:DocumentFiscalYearFocus", ())
    quarters = focus.get("dei:DocumentFiscalPeriodFocus", ())
    if len(years) != 1 or len(quarters) != 1:
        return {}
    year, quarter = next(iter(years)), next(iter(quarters))
    if not re.fullmatch(r"[0-9]{4}", year) or quarter not in {"Q1", "Q2", "Q3", "FY"}:
        return {}

    values = _cost_component_totals(document, cik, statements, units, filing.end)
    for element in document.iter("ix:nonfraction"):
        tag = _reported_tag(element)
        dates = contexts.get(element.get("contextref"))
        unit = units.get(element.get("unitref"))
        if tag not in _METRICS or dates is None or unit is None:
            continue
        start, end = dates
        eps = tag in _CONCEPTS["diluted_eps"]
        if eps != unit.endswith("/shares") or (end != filing.end and not (eps and start < end < filing.end and _within(start, end, 1))):
            continue
        exact = _exact_value(element)
        if exact is None:
            continue
        values.setdefault((tag, unit, start, end), set()).add(exact)

    facts = {}
    for (tag, unit, start, end), candidates in values.items():
        if len(candidates) != 1:
            continue
        namespace, name = tag.split(":", 1)
        rows = facts.setdefault(namespace, {}).setdefault(name, {}).setdefault("units", {}).setdefault(unit, [])
        exact = next(iter(candidates))
        value = int(exact) if exact == exact.to_integral_value() else float(exact)
        rows.append({"start": start.isoformat(), "end": end.isoformat(), "val": value,
                     "accn": filing.accession, "filed": filing.filed.isoformat() if filing.filed else None,
                     "form": filing.form, "fy": int(year), "fp": quarter})
    return facts


def read_periodic_filing_facts(cik: str, filing: _Filing, *, db_manager: Any, deadline: float) -> dict | None:
    """Reuse the same global limit and persisted cache as official EDGAR JSON."""
    if time.monotonic() >= deadline:
        return None

    def parse(body: bytes) -> dict | None:
        try:
            facts = filing_facts(body, cik, filing)
        except (ValueError, etree.Error, OverflowError):
            return None
        return {"cik": cik, "facts": facts} if facts else None

    version = "v2" if cik in _COST_BREAKDOWNS or cik == _QNT_CIK else "v1"
    result = _cached(_cache_path(db_manager), f"inline-{version}:{cik}:{filing.accession}", 7 * 86400, lambda: _request(
        filing.url, deadline, max_bytes=_BODY_LIMIT, parser=parse,
    ))
    if result.data and result.data.get("cik") == cik:
        return result.data
    return None
