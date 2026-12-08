"""Public current U.S. equity valuation inputs, with dated evidence per metric."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from threading import BoundedSemaphore
from urllib.parse import quote
from zoneinfo import ZoneInfo

from src.core.trading_calendar import get_next_trading_date, get_trading_dates, get_trading_session_close
from src.services.us_filing_source import _Observation, _cache_path, _cached, _read_cache, _ticker, get_filing_source
from src.services.us_quarterly_earnings import _date, _filings, _fund_symbols, _instant, _number, load_quarterly_earnings

_ET = ZoneInfo("America/New_York")
_SLOTS = BoundedSemaphore(6)
_QUOTE = "https://query1.finance.yahoo.com/v7/finance/quote"
_TIMESERIES = "https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries"
_QUOTE_FIELDS = ("symbol,quoteType,market,currency,shortName,longName,sector,morningstarSector,regularMarketTime,"
                 "regularMarketPrice,regularMarketPreviousClose,marketCap,sharesOutstanding,impliedSharesOutstanding")
_FLOW_FIELDS = {
    "ebit": ("OperatingIncomeLoss", "ProfitLossFromOperatingActivities"),
    "depreciation": ("DepreciationDepletionAndAmortization", "DepreciationDepletionAndAmortizationExpense",
                     "DepreciationAndAmortisationExpense"),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"),
}
_BALANCE_FIELDS = {
    "book_value": ("StockholdersEquity", "EquityAttributableToOwnersOfParent"),
    "cash": ("CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents"),
    "debt": ("ShortAndLongTermDebtTotal",),
    "preferred_equity": ("PreferredStockCarryingValue", "PreferredStockValue"),
    "minority_interest": ("MinorityInterest",),
}
_YAHOO_FIELDS = {
    "revenue": "TotalRevenue", "net_income": "NetIncome", "diluted_eps": "DilutedEPS",
    "ebit": "OperatingIncome", "depreciation": "DepreciationAndAmortization",
    "capex": "CapitalExpenditure", "operating_cash_flow": "OperatingCashFlow",
    "book_value": "StockholdersEquity", "cash": "CashAndCashEquivalents", "debt": "TotalDebt",
    "preferred_equity": "PreferredStockEquity", "minority_interest": "MinorityInterest",
}
_FLOWS = ("revenue", "net_income", "diluted_eps", "ebit", "depreciation", "capex", "operating_cash_flow")
_POSITIVE = {"revenue", "cash", "debt", "capex", "depreciation", "preferred_equity", "minority_interest"}
_ACCOUNTING_BASES = {"us_gaap", "ifrs"}
_ONE_DAY = timedelta(days=1)
_ISSUER_RELEASES = {"AAPL", "ARM", "CRDO", "GFS", "NBIS", "NOK", "NVDA"}

# The October 2026 NVIDIA Item 2.02 exhibit contains complete primary
# statements even though the corresponding 10-Q had yet to appear on EDGAR.
_NVDA_EXHIBIT_URL = "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000088/q3fy27pr.htm"
_NVDA_EXHIBIT_AT = datetime(2026, 11, 17, 21, 20, 51, tzinfo=timezone.utc)
_NVDA_EXHIBIT_FLOWS = {
    "ebit": (77_520_000_000, "US GAAP operating income"),
    "depreciation": (1_254_000_000, "Reported depreciation and amortization"),
    "capex": (4_422_000_000, "Purchases of property, equipment and intangible assets"),
    "operating_cash_flow": (48_253_000_000, "Net cash provided by operating activities"),
}
_NVDA_EXHIBIT_BALANCE = {
    "book_value": (266_666_000_000, "Reported shareholders' equity"),
    "cash": (29_089_000_000, "Cash and cash equivalents"),
    "debt": (32_371_000_000, "Reported short-term debt (zero) and long-term debt"),
}


def _now():
    return datetime.now(timezone.utc)


def _positive(value):
    number = _number(value)
    return number if number is not None and number > 0 else None


def _source(value, *, source, url, end, known, basis):
    return {"value": value, "source": source, "url": url, "period_end": end.isoformat(),
            "known_by": known.isoformat(), "basis": basis}


def _quote_url(symbol):
    return f"https://finance.yahoo.com/quote/{quote(symbol.replace('.', '-'), safe='')}/"


def _yahoo_json(url, params):
    from yfinance.data import YfData

    try:
        payload = YfData().get_raw_json(url, params=params, timeout=4)
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def _load_quote(symbol):
    payload = _yahoo_json(_QUOTE, {"symbols": symbol.replace(".", "-"), "fields": _QUOTE_FIELDS}) or {}
    outer = payload.get("quoteResponse")
    rows = outer.get("result") if isinstance(outer, dict) and not outer.get("error") else None
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(row := rows[0], dict):
        return _Observation(reason="quote_unavailable")
    if _ticker(row.get("symbol")) != symbol or row.get("market") != "us_market":
        return _Observation(reason="quote_identity_unverified")
    keys = _QUOTE_FIELDS.split(",")
    return _Observation({"quote": {key: row.get(key) for key in keys}})


def _load_yahoo_periods(symbol, now):
    request_symbol = symbol.replace(".", "-")
    types = {f"quarterly{field}": metric for metric, field in _YAHOO_FIELDS.items()}
    payload = _yahoo_json(f"{_TIMESERIES}/{quote(request_symbol, safe='')}", {
        "symbol": request_symbol, "type": ",".join(types),
        "period1": int((now - timedelta(days=850)).timestamp()), "period2": int(now.timestamp()),
    }) or {}
    outer = payload.get("timeseries")
    groups = outer.get("result") if isinstance(outer, dict) and not outer.get("error") else None
    if not isinstance(groups, list) or not len(groups) <= len(types):
        return _Observation(reason="statement_unavailable")
    found = defaultdict(dict)
    for group in groups:
        meta = group.get("meta") if isinstance(group, dict) else None
        if not isinstance(meta, dict) or meta.get("symbol") != [request_symbol]:
            continue
        kind = meta.get("type")
        if not isinstance(kind, list) or len(kind) != 1 or not isinstance(kind[0], str) or kind[0] not in types:
            continue
        observations = group.get(kind[0])
        metric = types[kind[0]]
        if not isinstance(observations, list) or len(observations) > 12:
            continue
        for point in observations:
            if not isinstance(point, dict) or point.get("periodType") != "3M" or point.get("currencyCode") != "USD":
                continue
            end = _date(point.get("asOfDate"))
            reported = point.get("reportedValue")
            amount = _number(reported.get("raw")) if isinstance(reported, dict) else None
            if end is None or end > now.astimezone(_ET).date() or amount is None:
                continue
            if metric == "capex" and amount <= 0:
                amount = -amount  # Yahoo reports investing outflows with a negative cash-flow sign.
            elif (metric == "capex" and amount > 0) or (metric in _POSITIVE and amount < 0):
                continue
            date_key = end.isoformat()
            if found[date_key].setdefault(metric, amount) != amount:
                found[date_key][metric] = None
    return _Observation({"quarters": dict(found)}) if found else _Observation(reason="statement_unavailable")


def _cached_at(path, key, ttl, loader, cutoff):
    now = _now()
    if now - cutoff > timedelta(minutes=2):
        saved = _read_cache(path, key)
        observation = saved.observation if saved else _Observation()
    else:
        observation = _cached(path, key, ttl, loader)
        cutoff = _now()
    stamp = observation.observed_at
    seen = datetime.fromtimestamp(stamp, timezone.utc) if stamp is not None else None
    if seen is None or seen > cutoff:
        return {}, None, observation.reason
    return observation.data or {}, seen, observation.reason


def _verified_periods(history, cutoff):
    periods = []
    basis = None
    for row in history.get("quarters") or []:
        end, start = _date(row.get("period_end")), _date(row.get("period_start"))
        year, fiscal = row.get("fiscal_year"), row.get("fiscal_quarter")
        if (end is None or start is None or not 70 <= (end - start).days <= 115 or type(year) is not int
                or type(fiscal) is not int or fiscal not in (1, 2, 3, 4) or end > cutoff.astimezone(_ET).date()):
            break
        reported_basis = row.get("accounting_basis")
        if row.get("currency") != "USD" or reported_basis not in _ACCOUNTING_BASES or (basis and reported_basis != basis):
            break
        if periods and (periods[-1][0] != year * 4 + fiscal + 1 or end + _ONE_DAY != periods[-1][1]):
            break
        periods.append((year * 4 + fiscal, start, end, row))
        basis = reported_basis
    return periods[:8]


def _facts(source, periods, cutoff):
    cik = source.get("cik")
    if not isinstance(cik, str) or not cik.isdigit() or not int(cik):
        return {}
    filings = _filings(source.get("filings"), cik, cutoff)
    facts = (source.get("facts") or {}).get("facts") or {}
    definitions = {
        "us-gaap": {name for terms in (*_FLOW_FIELDS.values(), *_BALANCE_FIELDS.values()) for name in terms}
                   | {"DebtCurrent", "LongTermDebtNoncurrent", "WeightedAverageNumberOfDilutedSharesOutstanding"},
        "dei": {"EntityCommonStockSharesOutstanding"},
    }
    definitions["ifrs-full"] = {"ProfitLossFromOperatingActivities", "DepreciationAndAmortisationExpense",
                                "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
                                "EquityAttributableToOwnersOfParent", "CashAndCashEquivalents"}
    allowed_ends = {end for _, _, end, _ in periods}
    first = min(allowed_ends, default=cutoff.astimezone(_ET).date()) - timedelta(days=120)
    instant = cutoff.astimezone(_ET).date()
    result = defaultdict(dict)
    for namespace, tags in definitions.items():
        entries = facts.get(namespace) or {}
        for name in tags:
            shares = namespace == "dei" or name == "WeightedAverageNumberOfDilutedSharesOutstanding"
            rows = ((entries.get(name) or {}).get("units") or {}).get("shares" if shares else "USD") or []
            for raw in rows:
                if not isinstance(raw, dict):
                    continue
                filing = filings.get(raw.get("accn"))
                end, start = _date(raw.get("end")), _date(raw.get("start"))
                value = _number(raw.get("val"))
                if (not filing or end is None or value is None or raw.get("form") != filing.form
                        or not first <= end <= instant or (start and start > end)):
                    continue
                if namespace != "dei" and (end not in allowed_ends or end != filing.end):
                    continue
                key = (start, end, filing.accession)
                if result[name].setdefault(key, (value, filing)) != (value, filing):
                    result[name][key] = None
    return result


def _point(rows, end, *, start=None, required_accession=None):
    valid = [point for (lo, hi, accession), point in rows.items() if point and lo == start and hi == end
             and (required_accession is None or accession == required_accession)]
    if not valid:
        return None
    latest = max(point[1].accepted_at for point in valid)
    edition = [point for point in valid if point[1].accepted_at == latest]
    return edition[0] if len({point[0] for point in edition}) == 1 else None


def _official_value(value, filings, end, basis):
    latest = max(filings, key=lambda filing: filing.accepted_at)
    result = _source(value, source="SEC EDGAR", url=latest.url, end=end, known=latest.accepted_at, basis=basis)
    if len(filings) > 1:
        result["components"] = [filing.public() for filing in filings]
    return result


def _sec_flow(facts, name, start, end, previous, fiscal):
    rows = facts.get(name, {})
    direct = _point(rows, end, start=start)
    if direct:
        return _official_value(direct[0], (direct[1],), end, name)
    if not previous or fiscal == 1:
        return None
    matches = []
    for (lo, hi, _), pair in rows.items():
        if not pair or not lo or hi != end or lo >= start:
            continue
        if not 70 * fiscal <= (hi - lo).days <= 110 * fiscal:
            continue
        # Use cumulative facts for the same tag/currency/fiscal start and a
        # matched, adjacent prior quarter, never separate Q4 EPS by subtraction.
        prefix = _point(rows, previous, start=lo)
        if prefix and prefix[1].accepted_at <= pair[1].accepted_at:
            matches.append((pair[0] - prefix[0], pair[1], prefix[1]))
    if not matches:
        return None
    newest = max(item[1].accepted_at for item in matches)
    candidates = [item for item in matches if item[1].accepted_at == newest]
    if len({item[0] for item in candidates}) != 1:
        return None
    amount, filing, before = candidates[0]
    return _official_value(amount, (filing, before), end, f"{name}: current fiscal YTD less prior fiscal YTD")


def _base_flow(row, metric, end, cutoff):
    value = _number(row["metrics"].get(metric))
    evidence = (row.get("metric_filings") or {}).get(metric) or []
    proofs = [(proof.get("url"), _instant(proof.get("known_by") or proof.get("accepted_at"))) for proof in evidence]
    if value is None or not proofs or any(not url or not known or known > cutoff for url, known in proofs):
        return None
    url, stamp = max(proofs, key=lambda proof: proof[1])
    return _source(value, source="SEC filings / issuer releases", url=url, end=end, known=stamp,
                   basis=(row.get("metric_methods") or {}).get(metric, "quarterly report"))


def _nvda_exhibit_matches(code, period, cutoff):
    fiscal_key, start, end, _row = period
    return (code == "NVDA" and fiscal_key == 2027 * 4 + 3 and start.isoformat() == "2026-07-27"
            and end.isoformat() == "2026-10-25" and cutoff >= _NVDA_EXHIBIT_AT)


def _add_nvda_exhibit(destination, fields, end):
    for metric, (amount, basis) in fields.items():
        destination.setdefault(metric, _source(amount, source="NVIDIA results (SEC exhibit 99.1)",
                                               url=_NVDA_EXHIBIT_URL, end=end, known=_NVDA_EXHIBIT_AT, basis=basis))


def _yahoo_for_period(quotes, end, official_revenue):
    if end.isoformat() in quotes:
        values = quotes[end.isoformat()]
    else:
        # Yahoo sometimes labels a week-based fiscal quarter by its calendar
        # month-end. Accept that alias only with a matching disclosed revenue.
        candidates = [values for label, values in quotes.items() if label[:7] == end.isoformat()[:7]
                      and abs((_date(label) - end).days) <= 7]
        if len(candidates) != 1 or official_revenue is None:
            return {}
        values = candidates[0]
    provider_revenue = _number(values.get("revenue"))
    if official_revenue is not None and (provider_revenue is None or
            abs(provider_revenue - official_revenue) > max(1000, abs(official_revenue) * 0.001)):
        return {}
    return values


def _aggregate(parts, end, *, basis, value):
    latest = max(parts, key=lambda source: source["known_by"])
    urls = [item["url"] for item in parts if item.get("url")]
    labels = list(dict.fromkeys(item["source"] for item in parts))
    return {"value": value, "source": " + ".join(labels), "url": latest.get("url"), "period_end": end.isoformat(),
            "known_by": latest["known_by"], "basis": basis, "source_urls": list(dict.fromkeys(urls))}


def _completed_session(cutoff):
    today = cutoff.astimezone(_ET).date()
    sessions = get_trading_dates("us", today - timedelta(days=14), today)
    if sessions is not None:
        for day in reversed(sessions):
            session = day.date()
            close = get_trading_session_close("us", session)
            if close and close <= cutoff:
                return session, close
    return None, None


def _quote_values(row, facts, cutoff, observed, symbol):
    if not row or observed is None or observed > cutoff or row.get("currency") != "USD":
        return {}, None
    end, close = _completed_session(cutoff)
    timestamp = row.get("regularMarketTime")
    if end is None or type(timestamp) is not int or not 946684800 <= timestamp <= int(cutoff.timestamp()):
        return {}, None
    quoted = datetime.fromtimestamp(timestamp, timezone.utc)
    quote_day = quoted.astimezone(_ET).date()
    current = _positive(row.get("regularMarketPrice"))
    if quote_day == end and quoted >= close:
        price = current
    elif quote_day == get_next_trading_date("us", end):
        price = _positive(row.get("regularMarketPreviousClose"))
    else:
        price = None
    if price is None:
        return {}, None
    make = lambda amount, basis: _source(amount, source="Yahoo Finance", url=_quote_url(symbol), end=end,
                                          known=observed, basis=basis)
    output = {"price": make(price, "last completed regular-session close")}
    reported_cap = _positive(row.get("marketCap"))
    quote_shares = _positive(row.get("sharesOutstanding"))
    implied = _positive(row.get("impliedSharesOutstanding"))
    candidates = [(day, value, filing) for (_, day, _), point in facts.get("EntityCommonStockSharesOutstanding", {}).items()
                  if point and point[0] > 0 and point[1].form.startswith("10-") and end - timedelta(days=150) <= day <= end
                  for value, filing in (point,)]
    if candidates and quote_shares is not None and implied is not None and abs(quote_shares - implied) / implied <= 0.02:
        newest = max(day for day, _, _ in candidates)
        latest = [(value, filing) for day, value, filing in candidates if day == newest]
        if len({value for value, _ in latest}) == 1:
            value, filing = latest[0]
            if abs(quote_shares - value) / value <= 0.05 and reported_cap and current and abs(reported_cap / (current * quote_shares) - 1) <= 0.04:
                output["shares_outstanding"] = make(quote_shares, "Yahoo issuer shares reconciled to SEC common shares and market cap")
                output["shares_outstanding"]["source_urls"] = [_quote_url(symbol), filing.url]
    if reported_cap and quote_day == end:
        output["market_cap"] = make(reported_cap, "provider market capitalization for completed quote session")
    elif "shares_outstanding" in output:
        output["market_cap"] = make(price * quote_shares, "completed close × reconciled issuer shares")
    return output, end


def _text(value):
    return value.strip()[:140] if isinstance(value, str) and value.strip().isprintable() else None


def get_us_valuation_inputs(symbol: str, *, as_of=None, db_manager=None) -> dict:
    """Read supported USD issuer inputs; older cutoffs only see eligible cached market data."""
    code, now = _ticker(symbol), _now()
    cutoff = now if as_of is None else _instant(as_of)
    result = {"symbol": code or symbol, "status": "unavailable", "as_of": (cutoff or now).isoformat(), "metrics": {}}
    if code is None or code in _fund_symbols():
        return {**result, "status": "unsupported", "reason": "unsupported_asset"}
    if cutoff is None or cutoff > now:
        return {**result, "reason": "invalid_cutoff"}
    if not _SLOTS.acquire(blocking=False):
        return {**result, "status": "pending", "reason": "provider_pending"}
    try:
        return _collect(code, cutoff, now, result, db_manager)
    finally:
        _SLOTS.release()


def _collect(code, cutoff, now, result, db_manager):
    path = _cache_path(db_manager)
    if path:
        path = path.with_name(path.name.removesuffix(".us-edgar.sqlite3") + ".us-valuation.sqlite3")
    last_session, _ = _completed_session(cutoff)
    market, quote_at, quote_reason = _cached_at(path, f"quote:{code}:{last_session}", 15 * 60,
                                              lambda: _load_quote(code), cutoff)
    quote_row = market.get("quote") or {}
    asset = _text(quote_row.get("quoteType"))
    if asset and asset != "EQUITY":
        return {**result, "status": "unsupported", "reason": "unsupported_asset", "asset_type": asset}
    source = get_filing_source(code, db_manager=db_manager, now=cutoff)
    history = load_quarterly_earnings(code, as_of=cutoff, db_manager=db_manager, filing_source=source)
    warnings = []
    if code in _ISSUER_RELEASES and source.get("reason") != "issuer_mismatch":
        from src.services.stock_earnings_history import _releases, merge_issuer_quarters

        try:
            releases = _releases(code, cutoff, db_manager, source)
            history = merge_issuer_quarters(history, releases, symbol=code, as_of=cutoff)
        except Exception:
            warnings.append("issuer_release_temporarily_unavailable")
    quarters = history.get("quarters") or []
    if history.get("reason") == "fund_not_applicable":
        return {**result, "status": "unsupported", "reason": "unsupported_asset"}
    if quarters and (quarters[0].get("currency") != "USD" or quarters[0].get("accounting_basis") not in _ACCOUNTING_BASES):
        return {**result, "status": "unsupported", "reason": "unsupported_reporting_currency_or_basis",
                "currency": quarters[0].get("currency"), "asset_type": asset}
    periods = _verified_periods(history, cutoff)
    facts = _facts(source, periods, cutoff)
    live = now - cutoff <= timedelta(minutes=2)
    visible_at = _now() if live else cutoff
    metrics, price_end = _quote_values(quote_row, facts, visible_at, quote_at, code)
    sector = _text(quote_row.get("sector") or quote_row.get("morningstarSector"))
    issuer = _text((source.get("facts") or {}).get("entityName"))
    result.update(company_name=issuer or _text(quote_row.get("longName") or quote_row.get("shortName")),
                  currency="USD" if periods or metrics else quote_row.get("currency"),
                  sector=sector, asset_type=asset, is_financial=sector.casefold() in {"financial services", "financials"} if sector else None,
                  price_date=price_end.isoformat() if price_end else None, as_of=visible_at.isoformat(), metrics=metrics)
    if not periods:
        pending = "provider_pending" in {source.get("reason"), quote_reason}
        return {**result, "status": "pending" if pending else "partial" if metrics else "unavailable",
                "reason": "provider_pending" if pending else "verified_fiscal_period_unavailable", "warnings": warnings}
    latest_end = periods[0][2]
    if (cutoff.astimezone(_ET).date() - latest_end).days > 185:
        warnings.append("stale_financial_period")
    period_values = []
    for position, (_key, start, end, row) in enumerate(periods):
        values = {key: item for key in ("revenue", "net_income", "diluted_eps", "operating_cash_flow")
                  if (item := _base_flow(row, key, end, cutoff)) is not None}
        previous = periods[position + 1][2] if position + 1 < len(periods) else None
        for metric, names in _FLOW_FIELDS.items():
            for name in names:
                item = _sec_flow(facts, name, start, end, previous, row["fiscal_quarter"])
                if item and (metric not in _POSITIVE or item["value"] >= 0):
                    values[metric] = item
                    break
        if _nvda_exhibit_matches(code, periods[position], cutoff):
            _add_nvda_exhibit(values, _NVDA_EXHIBIT_FLOWS, end)
        period_values.append(values)

    for metric, names in _BALANCE_FIELDS.items():
        for name in names:
            selected = _point(facts.get(name, {}), latest_end)
            if selected and (metric not in _POSITIVE or selected[0] >= 0):
                metrics[metric] = _official_value(selected[0], (selected[1],), latest_end, name)
                break
    if "debt" not in metrics:
        short = _point(facts.get("DebtCurrent", {}), latest_end)
        long = _point(facts.get("LongTermDebtNoncurrent", {}), latest_end)
        if short and long and min(short[0], long[0]) >= 0 and short[1] == long[1]:
            metrics["debt"] = _official_value(short[0] + long[0], (short[1],), latest_end, "reported current + non-current debt")
    if _nvda_exhibit_matches(code, periods[0], cutoff):
        _add_nvda_exhibit(metrics, _NVDA_EXHIBIT_BALANCE, latest_end)

    needs_statement = ({"book_value", "cash", "debt"} - metrics.keys()) or any(set(_FLOWS) - values.keys() for values in period_values[:4])
    if needs_statement:
        supplemental, seen, _ = _cached_at(path, f"statement:{code}", 12 * 3600, lambda: _load_yahoo_periods(code, now), cutoff)
        if seen is not None:
            result["as_of"] = max(visible_at, seen).isoformat()
            for position, values in enumerate(period_values):
                end = periods[position][2]
                official_revenue = (values.get("revenue") or {}).get("value")
                yahoo = _yahoo_for_period(supplemental.get("quarters") or {}, end, official_revenue)
                for metric, value in yahoo.items():
                    if value is None:
                        continue
                    if metric not in _FLOWS and position != 0:
                        continue
                    destination = values if metric in _FLOWS else metrics
                    destination.setdefault(metric, _source(value, source="Yahoo Finance", url=_quote_url(code) + "financials/",
                                                            end=end, known=seen, basis=f"quarterly {metric.replace('_', ' ')}"))

    if len(periods) < 4:
        warnings.append("four_contiguous_quarters_required")
    else:
        for period, values in zip(periods, period_values):
            ebit, depreciation = values.get("ebit"), values.get("depreciation")
            if ebit and depreciation:
                values["ebitda"] = _aggregate((ebit, depreciation), period[2], value=ebit["value"] + depreciation["value"],
                                               basis="Operating income + reported depreciation and amortization")
        for metric in (*_FLOWS, "ebitda"):
            parts = [values.get(metric) for values in period_values[:4]]
            if not all(parts):
                continue
            # As-filed EPS cannot be added across a material change in diluted
            # share scale. Where split evidence is incomplete use issuer earnings.
            if metric == "diluted_eps":
                numbers = []
                for period in periods[:4]:
                    _, start, end, _ = period
                    point = _point(facts.get("WeightedAverageNumberOfDilutedSharesOutstanding", {}), end, start=start)
                    if point and point[0] > 0:
                        numbers.append(point[0])
                    elif _nvda_exhibit_matches(code, period, cutoff):
                        numbers.append(24_186_000_000)
                if len(numbers) != 4 or max(numbers) / min(numbers) > 1.15:
                    warnings.append("diluted_eps_share_basis_unverified")
                    continue
            metrics[metric] = _aggregate(parts, latest_end, value=sum(item["value"] for item in parts),
                                         basis="Trailing four verified fiscal quarters")
        if len(periods) == 8:
            for metric in ("revenue", "ebitda"):
                prior = [values.get(metric) for values in period_values[4:]]
                if metric in metrics and all(prior) and (base := sum(item["value"] for item in prior)) > 0:
                    metrics[f"{metric}_growth_yoy"] = _aggregate((metrics[metric], *prior), latest_end,
                         value=metrics[metric]["value"] / base - 1, basis="Trailing four fiscal quarters vs preceding four")

    required = {"price", "market_cap", "revenue", "net_income", "book_value", "ebit", "debt", "cash", "depreciation", "capex", "operating_cash_flow"}
    complete = required <= metrics.keys() and "stale_financial_period" not in warnings
    return {**result, "status": "available" if complete else "partial" if metrics else "unavailable",
            "reason": None if complete else "incomplete_public_inputs", "warnings": list(dict.fromkeys(warnings))}
