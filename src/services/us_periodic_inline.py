"""Read consolidated period facts from the accepted SEC inline XBRL document."""

from __future__ import annotations

import re
import time
from decimal import Decimal
from typing import Any

from lxml import etree, html

from src.services.us_filing_source import _cache_path, _cached, _request
from src.services.us_quarterly_earnings import _CONCEPTS, _Filing, _date, _within

_BODY_LIMIT = 12 * 1024 * 1024
_CURRENCY = re.compile(r"iso4217:([A-Z]{3})", re.IGNORECASE)
_NUMBER = re.compile(r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?")
_METRICS = frozenset(tag for concepts in _CONCEPTS.values() for tag in concepts)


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


def _contexts(document, cik):
    result = {}
    for context in document.iter("xbrli:context"):
        if any(element.tag in {"xbrli:segment", "xbrli:scenario"} for element in context.iter()):
            continue  # No subsidiary, business segment, geography or non-GAAP dimension.
        identifiers = list(context.iter("xbrli:identifier"))
        if len(identifiers) != 1 or identifiers[0].text_content().strip().zfill(10) != cik:
            continue
        start = next((_date(value.text_content().strip()) for value in context.iter("xbrli:startdate")), None)
        end = next((_date(value.text_content().strip()) for value in context.iter("xbrli:enddate")), None)
        if start is not None and end is not None and start <= end:
            result[context.get("id")] = start, end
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


def filing_facts(body, cik, filing):
    """Read only same-issuer duration contexts and standard currency numeric tags."""
    document = html.fromstring(body)
    units, contexts = _units(document), _contexts(document, cik)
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

    values = {}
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
        scale, sign = element.get("scale", "0"), element.get("sign", "")
        number = element.text_content().strip()
        notation = element.get("format", "").split(":")[-1].replace("-", "")
        if (not _NUMBER.fullmatch(number) or scale not in {"0", "3", "6", "9"} or sign not in {"", "-"}
                or notation not in {"", "numdotdecimal"}):
            continue
        exact = Decimal(sign + number.replace(",", "")) * 10 ** int(scale)
        value = int(exact) if exact == exact.to_integral_value() else float(exact)
        values.setdefault((tag, unit, start, end), set()).add(value)

    facts = {}
    for (tag, unit, start, end), candidates in values.items():
        if len(candidates) != 1:
            continue
        namespace, name = tag.split(":", 1)
        rows = facts.setdefault(namespace, {}).setdefault(name, {}).setdefault("units", {}).setdefault(unit, [])
        rows.append({"start": start.isoformat(), "end": end.isoformat(), "val": next(iter(candidates)),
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

    result = _cached(_cache_path(db_manager), f"inline-v1:{cik}:{filing.accession}", 7 * 86400, lambda: _request(
        filing.url, deadline, max_bytes=_BODY_LIMIT, parser=parse,
    ))
    if result.data and result.data.get("cik") == cik:
        return result.data
    return None
