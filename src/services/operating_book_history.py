"""As-filed US common equity joined to the first subsequent regular close."""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from math import isfinite
from zoneinfo import ZoneInfo

from src.core.trading_calendar import get_trading_dates, get_trading_session_close
from src.services.us_filing_source import _cache_path, _cik, _read_cache, _ticker, get_filing_source
from src.services.us_quarterly_earnings import (
    _CONCEPTS,
    _date,
    _facts,
    _filings,
    _fund_symbols,
    _instant,
    _map,
    _metric_candidates,
    _number,
    _reconcile_fiscal_years,
    _selection,
)

_ET = ZoneInfo("America/New_York")
_DAY = timedelta(days=1)
_PERIODIC = {"10-Q", "10-K"}
_PREFERRED_CARRYING = ("PreferredStockCarryingValue", "PreferredStockValueOutstanding")
_PREFERRED_COUNTS = ("PreferredStockSharesOutstanding", "PreferredStockSharesIssued")
_COMMON_COMPONENTS = (
    "CommonStocksIncludingAdditionalPaidInCapital", "CommonStockValue", "AdditionalPaidInCapitalCommonStock",
    "RetainedEarningsAccumulatedDeficit", "AccumulatedOtherComprehensiveIncomeLossNetOfTax",
    "TreasuryStockValue",
)
_BALANCE_TAGS = (
    "StockholdersEquity", "CashAndCashEquivalentsAtCarryingValue", "PreferredStockValue", "PreferredStockSharesAuthorized",
    *_PREFERRED_CARRYING, *_PREFERRED_COUNTS, *_COMMON_COMPONENTS,
)


def _five_years_before(day):
    try:
        return day.replace(year=day.year - 5)
    except ValueError:
        return day.replace(year=day.year - 5, day=28)


def _issuer_tickers(source, cik, db_manager):
    tickers = source.get("tickers")
    if not isinstance(tickers, list):
        cached = _read_cache(_cache_path(db_manager), f"submissions:{cik}")
        data = _map(cached.observation.data) if cached else {}
        tickers = data.get("tickers") if _cik(data.get("cik")) == cik else None
    if not isinstance(tickers, list) or not tickers or any(_ticker(value) is None for value in tickers):
        return set()
    return {_ticker(value) for value in tickers}


def _sections(raw_facts, filings):
    namespaces = _map(raw_facts.get("facts"))
    gaap = _map(namespaces.get("us-gaap"))
    balances = defaultdict(dict)
    for tag in _BALANCE_TAGS:
        unit = "shares" if tag in (*_PREFERRED_COUNTS, "PreferredStockSharesAuthorized") else "USD"
        rows = _map(_map(gaap.get(tag)).get("units")).get(unit) or ()
        for raw in rows:
            item = _map(raw)
            filing = filings.get(item.get("accn"))
            if (filing and item.get("form") == filing.form and item.get("start") is None
                    and _date(item.get("end")) == filing.end and (number := _number(item.get("val"))) is not None):
                values = balances[filing.accession]
                if values.setdefault(tag, number) != number:
                    values[tag] = None  # Reject inconsistent duplicate facts for this accession/context.
    return balances


def _common_book(values):
    equity = values.get("StockholdersEquity")
    if equity is None:
        return None
    carrying = [values[tag] for tag in _PREFERRED_CARRYING if tag in values]
    if any(tag in values and values[tag] is None for tag in (*_PREFERRED_COUNTS, "PreferredStockValue")):
        return None
    outstanding = values.get("PreferredStockSharesOutstanding")
    issued = values.get("PreferredStockSharesIssued")
    par = values.get("PreferredStockValue")
    if carrying and (None in carrying or len(set(carrying)) != 1 or carrying[0] < 0):
        return None
    # Shares outstanding take precedence over authorized or treasury-held shares.
    issued_scope = issued if outstanding is None else outstanding
    if issued_scope == 0 or (values.get("PreferredStockSharesAuthorized") == 0 and issued_scope is None):
        return equity if (not carrying or carrying[0] == 0) and not (par and par > 0) else None
    if carrying:
        return equity - carrying[0] if carrying[0] > 0 or issued_scope is None else None
    if (issued_scope and issued_scope > 0) or (par and par > 0):
        return None
    capital = values.get("CommonStocksIncludingAdditionalPaidInCapital")
    common_stock = values.get("CommonStockValue")
    paid_in_common = values.get("AdditionalPaidInCapitalCommonStock")
    if capital is None and common_stock is not None and paid_in_common is not None:
        capital = common_stock + paid_in_common
    retained = values.get("RetainedEarningsAccumulatedDeficit")
    aoci = values.get("AccumulatedOtherComprehensiveIncomeLossNetOfTax")
    treasury = values.get("TreasuryStockValue", 0)
    if None in (capital, retained, aoci, treasury) or treasury < 0:
        return None
    # USD CompanyFacts values can reflect statements rounded to thousands/millions.
    # Reconcile within presentation rounding and stay strict for small issuers.
    common = capital + retained + aoci - treasury
    return equity if abs(common - equity) <= min(2_000_000, abs(equity) * 0.00001) else None


def _cover_shares(raw_facts, filings):
    dei = _map(_map(raw_facts.get("facts")).get("dei"))
    tag = _map(dei.get("EntityCommonStockSharesOutstanding"))
    out = defaultdict(set)
    for raw in _map(tag.get("units")).get("shares") or ():
        item = _map(raw)
        filing = filings.get(item.get("accn"))
        measured = _date(item.get("end"))
        shares = _number(item.get("val"))
        if (filing and item.get("form") == filing.form and item.get("start") is None and measured
                and filing.end <= measured <= filing.accepted_at.astimezone(_ET).date() and shares and shares > 0):
            out[measured, filing.accepted_at].add((shares, filing.url))
    return out


def _shares_as_known(shares, session, closed_at):
    newest = max((key for key in shares if 0 <= (session - key[0]).days <= 120 and key[1] < closed_at), default=None)
    if newest and len({count for count, _ in shares[newest]}) == 1:
        count, url = min(shares[newest])
        return newest[0], count, url
    return None


def _revenue_by_end(raw_facts, filings, cik):
    concepts = set(_CONCEPTS["revenue"]) - {"ifrs-full:Revenue"}
    points = [point for point in _facts(raw_facts, filings, cik) if point.concept in concepts and point.unit == "USD"]
    result = defaultdict(list)
    for point in _reconcile_fiscal_years(points):
        if point.fiscal_year is not None and point.fiscal_quarter is not None:
            result[point.end].append(point)
    return result


def _quarter_revenue(points, previous):
    identity = {(p.fiscal_year, p.fiscal_quarter) for p in points}
    if len(identity) != 1:
        return None
    year, quarter = next(iter(identity))
    end = points[0].end
    prior_identity = (year, quarter - 1) if quarter > 1 else (year - 1, 4)
    prior = [point for point in previous if (point.fiscal_year, point.fiscal_quarter) == prior_identity]
    starts = {point.end + _DAY for point in prior if 70 <= (end - point.end).days <= 115}
    if not starts:
        starts = {point.start for point in points if point.exact_quarter}
    if len(starts) != 1:
        return None
    start = next(iter(starts))
    candidates = _metric_candidates("revenue", points, prior, start, quarter)
    by_concept = {concept: metric.value for concept in _CONCEPTS["revenue"]
                  if (metric := _selection([item for item in candidates if item[1].concept == concept], "USD"))
                  and metric.value >= 0}
    return year * 4 + quarter, start, end, by_concept


def _ttm_revenue(filing, ends, revenue):
    if len(ends) < 4:
        return None
    rows = []
    for end in ends:
        rows.append([point for point in revenue[end] if point.filing.accepted_at <= filing.accepted_at])
    rows[0] = [point for point in rows[0] if point.filing.accession == filing.accession]
    segments = [_quarter_revenue(points, rows[i + 1] if i + 1 < len(rows) else []) for i, points in enumerate(rows[:4])]
    if not all(segments) or any(new[0] - old[0] != 1 or old[2] + _DAY != new[1] for new, old in zip(segments, segments[1:])):
        return None
    for concept in _CONCEPTS["revenue"]:
        if all(concept in segment[3] for segment in segments):
            return _number(sum(segment[3][concept] for segment in segments))
    return None


def _eligible_reports(source, cik, cutoff):
    raw_facts = _map(source.get("facts"))
    if _cik(raw_facts.get("cik")) not in (None, cik):
        return [], {}
    filings = {key: filing for key, filing in _filings(source.get("filings"), cik, cutoff).items()
               if filing.form.removesuffix("/A") in _PERIODIC}
    balances = _sections(raw_facts, filings)
    revenues = _revenue_by_end(raw_facts, filings, cik)
    by_end = defaultdict(list)
    for filing in filings.values():
        by_end[filing.end].append(filing)
    ends = sorted(by_end, reverse=True)
    oldest = _five_years_before(cutoff.astimezone(_ET).date())
    reports = []
    for position, end in enumerate(ends[:20]):
        if end < oldest:
            break
        for filing in sorted(by_end[end], key=lambda item: item.accepted_at):
            balance = balances.get(filing.accession, {})
            cash, book = balance.get("CashAndCashEquivalentsAtCarryingValue"), _common_book(balance)
            if cash is None or cash < 0 or book is None:
                continue
            revenue = _ttm_revenue(filing, ends[position:position + 5], revenues)
            if revenue is not None and revenue > 0:
                reports.append((filing, {"fiscal_end": end.isoformat(), "filed_at": filing.accepted_at.isoformat(),
                                         "book_value": book, "cash": cash, "revenue_ttm": revenue, "sec_url": filing.url}))
                break
    return reports, _cover_shares(raw_facts, filings)


def _first_quote(filed_at, sessions, cutoff):
    start = bisect_left(sessions, filed_at.astimezone(_ET).date())
    for session in sessions[start:start + 2]:
        closed_at = get_trading_session_close("us", session)
        if closed_at is None or closed_at > cutoff:
            return None
        if filed_at < closed_at:
            return session, closed_at
    return None


def _shares_at_close(cover_shares, prices, quote_date, closed_at):
    shares = _shares_as_known(cover_shares, quote_date, closed_at)
    if not shares:
        return None
    measured, raw_shares, share_url = shares
    multiplier = prices.shares_multiplier(after=measured, through=quote_date)
    if multiplier is None:
        return None
    try:
        count = float(Decimal(str(raw_shares)) * multiplier)
    except (InvalidOperation, OverflowError):
        return None
    return (count, measured, share_url) if isfinite(count) and count > 0 else None


def _sample(record, filing, prices, cover_shares, sessions, cutoff):
    selected = _first_quote(filing.accepted_at, sessions, cutoff)
    if not selected:
        return None
    quote_date, closed_at = selected
    price = prices.prices.get(quote_date)
    if (not price or price.session_date != quote_date or price.closed_at != closed_at or not price.source_url
            or not isfinite(price.close) or price.close <= 0):
        return None
    shares = _shares_at_close(cover_shares, prices, quote_date, closed_at)
    if not shares:
        return None
    count, measured, share_url = shares
    market_cap = price.close * count
    if not isfinite(market_cap) or market_cap <= 0:
        return None
    return {**record, "quote_date": quote_date.isoformat(), "market_cap": market_cap,
            "shares_outstanding": count, "share_date": measured.isoformat(), "share_url": share_url,
            "price_url": price.source_url}


def load_operating_book_history(symbol, *, as_of, db_manager=None):
    """Return at most twenty no-lookahead common-equity valuation observations."""
    empty = {"samples": [], "latest": None}
    cutoff = _instant(as_of)
    if cutoff is None or cutoff > datetime.now(timezone.utc):
        return {**empty, "reason": "invalid_cutoff"}
    code = _ticker(symbol)
    if code is None or code in _fund_symbols():
        return {**empty, "reason": "unsupported_asset"}
    source = get_filing_source(code, db_manager=db_manager, now=cutoff)
    cik = _cik(source.get("cik"))
    if not cik or source.get("reason") in {"issuer_mismatch", "unsupported_asset", "symbol_not_found"}:
        return {**empty, "reason": source.get("reason") or "filings_unavailable"}
    if not source.get("facts") or not source.get("filings"):
        return {**empty, "reason": source.get("reason") or "filings_unavailable"}
    if _issuer_tickers(source, cik, db_manager) != {code} or "." in code:
        return {**empty, "reason": "unverified_share_scope"}
    reports, shares = _eligible_reports(source, cik, cutoff)
    if not reports or not shares:
        return {**empty, "reason": "insufficient_filing_history" if shares else "unverified_share_scope"}
    latest = reports[0][1].copy()
    sessions = get_trading_dates("us", _five_years_before(cutoff.astimezone(_ET).date()), cutoff.astimezone(_ET).date())
    if sessions is None:
        return {**empty, "latest": latest, "reason": "calendar_unavailable"}
    dates = [item.date() for item in sessions]

    from src.services.operating_book_prices import load_operating_book_prices

    prices = load_operating_book_prices(code, as_of=cutoff, db_manager=db_manager)
    if prices.currency != "USD" or not prices.prices:
        return {**empty, "latest": latest, "reason": prices.reason or "prices_unavailable"}
    recent = prices.prices[max(prices.prices)]
    if cover := _shares_at_close(shares, prices, recent.session_date, recent.closed_at):
        count, measured, url = cover
        latest.update(shares_outstanding=count, share_date=measured.isoformat(), share_url=url,
                      shares_session=recent.session_date.isoformat())
    samples = [sample for filing, record in reports if (sample := _sample(record, filing, prices, shares, dates, cutoff))]
    return {"samples": samples, "latest": latest,
            "reason": None if len(samples) == 20 else "partial_history" if samples else "no_matching_valuation_samples"}
