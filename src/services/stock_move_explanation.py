"""Price-move evidence captured with an individual stock report."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import islice
from math import isfinite
from typing import Any

from data_provider.realtime_types import RealtimeSource
from src.core.trading_calendar import (
    MARKET_TIMEZONE, get_market_for_stock, get_market_now, get_trading_dates,
    get_trading_session_close, get_trading_session_open,
)
from src.data.stock_mapping import foreign_stock_english_aliases
from src.report_language import normalize_report_language
from src.search_service import SearchResult, SearchService
from src.services.report_news_evidence import (
    LINK_ONLY, SOURCE_METADATA, normalize_report_news_url, public_report_news_url,
)

_ACTIVE_PHASES = {"intraday", "lunch_break", "closing_auction"}
_PHASES = _ACTIVE_PHASES | {"premarket", "postmarket", "non_trading", "unknown"}
_PRICE_BASES = {"provider_adjusted", "split_dividend_adjusted", "unadjusted"}
_QUOTE_SOURCES = {source.value for source in RealtimeSource if source is not RealtimeSource.FALLBACK}
_SOURCE_TOKEN = re.compile(r"[\w .()/-]{1,80}")
_CURRENCY = re.compile(r"[A-Z]{3}")
_MAX_QUOTE_AGE = timedelta(minutes=30)
_ANNOUNCEMENT = re.compile(
    r"\b(?:announc\w+|earnings|guidance|buyback|dividend|merger|acquir\w+|recall|lawsuit|"
    r"settlement|hearing|investigation|regulatory approval|trading halt|contract award|sec 8-k)\b"
    r"|财报|业绩|公告|分红|回购|并购|诉讼|调查|获批|中标|停牌|听证",
    re.IGNORECASE,
)
_SPECULATION = re.compile(r"\b(?:may|might|could|rumou?rs?|speculation|expected to)\b|传闻|可能|或将|预计", re.IGNORECASE)
_OTHER_TIME = re.compile(r"\b(?:yesterday|last week|last session|prior session)\b|昨日|昨天|前一日|上周", re.IGNORECASE)
_ATTRIBUTION_EN_CATALYST_KEYWORDS = (
    r"earnings|results|guidance|outlook|revenue|sales|profit|profits|margins?|forecast|estimates?|"
    r"buyback|dividend|merger|acquisition|deal|contract|backlog|orders?|shipments?|upgrade|downgrade|"
    r"rating|target|approval|trial|lawsuit|settlement|investigation|fine|recall|filing|tariff|tariffs|"
    r"rates?|yields?|demand|supply|prices?"
)
_ATTRIBUTION_EN_PASSIVE = (
    r"driven by|lifted by|boosted by|bolstered by|buoyed by|fueled by|supported by|"
    r"weighed down by|pressured by|dragged (?:down |lower )?by|pulled (?:down |lower )?by|"
    r"hurt by|hit by|sparked by|spurred by"
)
_ATTRIBUTION_EN = re.compile(
    r"^(?P<issuer>[^,;:!?]{1,85}?)\s+(?:stock|shares?|share price)\s+"
    r"(?P<direction>rise|rises|rose|rally|rallies|rallied|climb|climbs|climbed|jump|jumps|jumped|"
    r"gain|gains|gained|advance|advances|advanced|surge|surges|surged|rebound|rebounds|rebounded|"
    r"soar|soars|soared|fall|falls|fell|slide|slides|slid|drop|drops|dropped|slip|slips|slipped|"
    r"sink|sinks|sank|decline|declines|declined|plunge|plunges|plunged|tumble|tumbles|tumbled|"
    r"slump|slumps|slumped|retreat|retreats|retreated)\b"
    r"(?:\s+(?:by\s+)?[+-]?\d+(?:\.\d+)?%)?"
    r"(?:\s+(?:today|in early trading|in afternoon trading|Monday|Tuesday|Wednesday|Thursday|Friday))?"
    rf"(?:,\s+(?:{_ATTRIBUTION_EN_PASSIVE})|\s+(?:because of|due to|{_ATTRIBUTION_EN_PASSIVE}|in response to|"
    r"as investors reacted to|"
    r"on(?!\s+(?:\d|(?:Monday|Tuesday|Wednesday|Thursday|Friday|Wall Street)\b))"
    rf"(?=[^;]*\b(?:{_ATTRIBUTION_EN_CATALYST_KEYWORDS})\b)))\s+"
    r"(?P<factor>[^;]{5,180})$", re.IGNORECASE,
)
_ATTRIBUTION_ZH = re.compile(
    r"^(?P<issuer>[^，。！？；]{1,40}?)(?:股价|股份)(?:因|受)(?P<factor>[^，。！？；]{3,100}?)"
    r"(?:推动|提振|影响|拖累|打压)?(?:而)?(?P<direction>上涨|大涨|走高|拉升|飙升|反弹|攀升|暴涨|下跌|大跌|走低|下挫|重挫|回落|暴跌|下滑)[。！]?$"
)
_UP_WORDS = {
    "rise", "rises", "rose", "rally", "rallies", "rallied", "climb", "climbs", "climbed",
    "jump", "jumps", "jumped", "gain", "gains", "gained", "advance", "advances", "advanced",
    "surge", "surges", "surged", "rebound", "rebounds", "rebounded", "soar", "soars", "soared",
    "上涨", "大涨", "走高", "拉升", "飙升", "反弹", "攀升", "暴涨",
}
_TOPICS = (
    (re.compile(r"\b(?:earnings|guidance)\b|财报|业绩", re.IGNORECASE),
     {"zh": "财报或业绩指引", "en": "its earnings or guidance", "ko": "실적 또는 실적 전망"}),
    (re.compile(r"\b(?:buyback|dividend|merger|acquir\w+)\b|分红|回购|并购", re.IGNORECASE),
     {"zh": "资本运作", "en": "a corporate transaction or capital return", "ko": "기업 거래 또는 주주 환원"}),
    (re.compile(r"\b(?:lawsuit|settlement|hearing|investigation|regulatory approval)\b|诉讼|调查|获批|听证", re.IGNORECASE),
     {"zh": "监管或法律事项", "en": "a regulatory or legal matter", "ko": "규제 또는 법률 사안"}),
)
_OTHER_TOPIC = {"zh": "公司进展", "en": "a company development", "ko": "회사 소식"}


@dataclass(frozen=True)
class _Sessions:
    date: date
    previous: date
    open_at: datetime
    close_at: datetime
    previous_close_at: datetime


@dataclass(frozen=True)
class _Move:
    sessions: _Sessions
    observed_at: datetime
    price: float
    previous_close: float
    source: str
    basis: str
    price_basis: str | None = None
    currency: str | None = None

    @property
    def change_pct(self) -> float:
        return round((self.price / self.previous_close - 1) * 100, 4)


def _mapping(value: Any) -> Mapping:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit * 3:
        return ""
    return " ".join(value.split())[:limit]


def _source(value: Any) -> str | None:
    if isinstance(value, str) and _SOURCE_TOKEN.fullmatch(value) and value.casefold() not in {"unknown", "fallback"}:
        return value
    return None


def _number(value: Any) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        return float(value) if isfinite(value) else None
    except OverflowError:
        return None


def _positive(value: Any) -> float | None:
    number = _number(value)
    return number if number is not None and number > 0 else None


def _aware(value: Any) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    return value if isinstance(value, datetime) and value.utcoffset() is not None else None


def _day(value: Any) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return None


def _code(value: Any) -> str:
    return value.strip().upper().removesuffix(".US").replace("-", ".") if isinstance(value, str) else ""


def _currency(value: Any) -> str | None:
    return value if isinstance(value, str) and _CURRENCY.fullmatch(value) else None


def _basis(value: Any) -> str | None:
    return value if isinstance(value, str) and value in _PRICE_BASES else None


def _sessions(market: str, session: date | None) -> _Sessions | None:
    if session is None:
        return None
    dates = get_trading_dates(market, session - timedelta(days=30), session)
    if dates is None or len(dates) < 2 or dates[-1].date() != session:
        return None
    previous = dates[-2].date()
    open_at = get_trading_session_open(market, session)
    close_at = get_trading_session_close(market, session)
    previous_close = get_trading_session_close(market, previous)
    if open_at is None or close_at is None or previous_close is None or not previous_close < open_at < close_at:
        return None
    return _Sessions(session, previous, open_at, close_at, previous_close)


def _usable_pair(price: float | None, previous: float | None, given_change: Any = None) -> bool:
    if price is None or previous is None or not isfinite(computed := (price / previous - 1) * 100):
        return False
    disclosed = _number(given_change)
    # Large disagreements indicate that the figures may use different dates or price conventions.
    return disclosed is None or abs(computed - disclosed) <= 0.15


def _quote_move(
    context: Mapping, stock: str, market: str, report_at: datetime, phase: str, session_day: date | None,
) -> _Move | None:
    if phase not in _ACTIVE_PHASES:
        return None
    quote = _mapping(context.get("realtime_quote_raw") or context.get("realtime_quote"))
    session = _sessions(market, session_day)
    stamp = _aware(quote.get("provider_timestamp"))
    source = _source(quote.get("source"))
    if (
        session is None or stamp is None or source not in _QUOTE_SOURCES
        or _code(quote.get("code")) != stock or quote.get("market") not in (None, market)
        or quote.get("is_stale") is True or quote.get("data_quality") == "unavailable"
        or (_number(quote.get("stale_seconds")) or 0) > _MAX_QUOTE_AGE.total_seconds()
        or not session.open_at <= stamp <= report_at <= session.close_at
        or report_at - stamp > _MAX_QUOTE_AGE
        or (quote.get("quote_date") is not None and _day(quote["quote_date"]) != session.date)
    ):
        return None
    price = _positive(quote.get("price"))
    previous = _positive(quote.get("pre_close") if quote.get("pre_close") is not None else quote.get("previous_close"))
    if not _usable_pair(price, previous, quote.get("change_pct")):
        return None
    return _Move(session, stamp, price, previous, source, "session_quote", _basis(quote.get("price_basis")), _currency(quote.get("currency")))


def _captured_prices(snapshot: Mapping, stock: str, market: str, report_at: datetime, session: _Sessions) -> _Move | None:
    source, basis = _source(snapshot.get("source")), _basis(snapshot.get("price_basis"))
    if (
        snapshot.get("version") != 1 or _code(snapshot.get("stock_code")) != stock or snapshot.get("market") != market
        or _aware(snapshot.get("report_at")) != report_at or _day(snapshot.get("as_of_session")) != session.date
        or not isinstance(rows := snapshot.get("bars"), list) or not source or not basis
    ):
        return None
    prices = {}
    for row in rows[-120:]:
        if not isinstance(row, (tuple, list)) or len(row) != 6:
            continue
        day = _day(row[0])
        if day not in (session.previous, session.date):
            continue
        if day in prices:
            return None
        prices[day] = _positive(row[4])
    price, previous = prices.get(session.date), prices.get(session.previous)
    if not _usable_pair(price, previous):
        return None
    return _Move(session, session.close_at, price, previous, source, "completed_daily_close", basis, _currency(snapshot.get("currency")))


def _saved_prices(context: Mapping, stock: str, report_at: datetime, session: _Sessions) -> _Move | None:
    saved = _mapping(context.get("enhanced_context")) or context
    latest, prior = (_mapping(saved.get(key)) for key in ("today", "yesterday"))
    source, basis = _source(latest.get("data_source")), _basis(latest.get("price_basis"))
    latest_at, prior_at = (_aware(row.get("updated_at")) for row in (latest, prior))
    if (
        _day(latest.get("date")) != session.date or _day(prior.get("date")) != session.previous
        or any(_code(row.get("code") or saved.get("code") or context.get("code")) != stock for row in (latest, prior))
        or source is None or source != _source(prior.get("data_source")) or basis is None
        or any(row.get("is_estimated") or row.get("is_partial_bar") for row in (latest, prior))
        or latest_at is None or prior_at is None
        or not session.close_at <= latest_at <= report_at or not session.previous_close_at <= prior_at <= report_at
        or basis != _basis(prior.get("price_basis")) or (basis != "unadjusted" and latest_at != prior_at)
    ):
        return None
    price, previous = _positive(latest.get("close")), _positive(prior.get("close"))
    if not _usable_pair(price, previous, latest.get("pct_chg")):
        return None
    return _Move(session, session.close_at, price, previous, source, "completed_daily_close", basis, _currency(latest.get("currency")))


def _reported_factor(title: str, stock: str, name: str, published: datetime, move: _Move) -> str | None:
    if published < move.sessions.open_at or _SPECULATION.search(title) or _OTHER_TIME.search(title):
        return None
    match = _ATTRIBUTION_EN.fullmatch(title) or _ATTRIBUTION_ZH.fullmatch(title)
    if match is None:
        return None
    direction = "up" if match["direction"].casefold() in _UP_WORDS else "down"
    if direction != _direction(move.change_pct):
        return None
    names = [name, *foreign_stock_english_aliases(stock, name)]
    issuer_terms = {term.casefold() for value in names for term in SearchService._company_identity_terms(value)}
    issuer_terms.add(_code(stock).casefold())
    subject = re.sub(r"(?:'s|’s)$", "", match["issuer"].strip(), flags=re.IGNORECASE)
    if subject.casefold() not in issuer_terms:
        return None
    return match["factor"].rstrip(".。")


def qualified_stock_move_news(items: Iterable, stock: str, name: str, *, since: datetime, through: datetime):
    """Apply the same timestamp, publisher and company gate before and after retrieval."""
    for item in islice(items or (), 64):
        if isinstance(item, SearchResult):
            item = vars(item)
        row = _mapping(item)
        channel = _text(row.get("source_channel") or row.get("source"), 100).casefold()
        verification = row.get("verification")
        if (
            verification in (LINK_ONLY, "search_discovery")
            or ("codex" in channel and verification != SOURCE_METADATA)
            or (verification != SOURCE_METADATA and channel not in ("finnhub", "local intelligence"))
        ):
            continue
        title = _text(row.get("title"), 300)
        publisher = _text(row.get("publisher") or row.get("source"), 100)
        url = public_report_news_url(row.get("url"))
        published = _aware(row.get("published_at") or row.get("published_date"))
        updated = _aware(row.get("updated_at")) if row.get("updated_at") else published
        if not title or not publisher or not url or published is None or updated is None or not (
            since < published <= updated <= through
        ):
            continue
        scored = SearchService._score_news_relevance(
            SearchResult(title=title, snippet="", source="", url=""), stock_code=stock, stock_name=name,
        )
        if scored.relevance_category != "direct_company_news":
            continue
        yield title, publisher, url, published


def _catalysts(items: Iterable, stock: str, name: str, move: _Move) -> list[dict]:
    candidates = []
    for title, publisher, url, published in qualified_stock_move_news(
        items, stock, name, since=move.sessions.previous_close_at, through=move.observed_at,
    ):
        factor = _reported_factor(title, stock, name, published, move)
        event_headline = bool(_ANNOUNCEMENT.search(title)) and not _SPECULATION.search(title)
        priority = 2 if factor else 1 if event_headline else 0
        candidates.append((priority, published, {
            "title": title, "url": url, "publisher": publisher, "published_at": published.isoformat(),
            "relationship": "reported_explanation" if factor else "issuer_event" if event_headline else "related_issuer_coverage",
            **({"reported_factor": factor} if factor else {}),
        }))
    unique = {}
    for _, _, row in sorted(candidates, key=lambda evidence: (evidence[0], evidence[1]), reverse=True):
        unique.setdefault(normalize_report_news_url(row["url"]), row)
    return list(unique.values())[:3]


def _direction(change: float) -> str:
    return "up" if change > 0 else "down" if change < 0 else "flat"


def _comparison_basis(basis: str | None, source: str) -> str | None:
    # The saved Yahoo daily fetcher explicitly requests auto_adjust=True.
    if basis == "provider_adjusted" and source.casefold() in {"yfinancefetcher", "yfinance", "yahoo finance"}:
        return "split_dividend_adjusted"
    return basis


def _comparisons(context: Mapping, market: str, move: _Move) -> list[dict]:
    rows = context.get("comparisons", ())
    expected_basis = _comparison_basis(move.price_basis, move.source)
    if not isinstance(rows, (list, tuple)) or not expected_basis:
        return []
    comparisons = {}
    for raw in rows[:8]:
        row = _mapping(raw)
        kind = row.get("kind")
        name = _text(row.get("name"), 100)
        source = _source(row.get("source"))
        change = _number(row.get("change_pct"))
        if (
            kind not in ("benchmark", "sector") or not name or not source or change is None or change < -100
            or row.get("market") != market or row.get("basis") != move.basis
            or _comparison_basis(_basis(row.get("price_basis")), source) != expected_basis
            or _day(row.get("session_date")) != move.sessions.date
            or _day(row.get("previous_session_date")) != move.sessions.previous
        ):
            continue
        when = _aware(row.get("observed_at"))
        if row.get("observed_at") is not None and (when is None or when > move.observed_at):
            continue
        if move.basis == "session_quote" and (when is None or move.observed_at - when > timedelta(minutes=5)):
            continue
        first_direction, second_direction = _direction(move.change_pct), _direction(change)
        comparisons.setdefault(kind, {
            "kind": kind, "name": name, "symbol": _text(row.get("symbol"), 20) or None,
            "session_date": move.sessions.date.isoformat(), "change_pct": round(change, 4),
            "relative_change_pct": round(move.change_pct - change, 4), "source": source,
            "source_url": public_report_news_url(row.get("source_url")) or None,
            "relationship": "flat" if "flat" in (first_direction, second_direction) else (
                "same_direction" if first_direction == second_direction else "opposite_direction"
            ),
        })
    return list(comparisons.values())


def _explanation(catalysts: list[dict], comparisons: list[dict], language: str) -> dict:
    lang = normalize_report_language(language)
    event = next((row for row in catalysts if row["relationship"] == "issuer_event"), None)
    attribution = next((row for row in catalysts if row["relationship"] == "reported_explanation"), None)
    co_move = next((row for row in comparisons if row["relationship"] == "same_direction"), None)
    if attribution:
        publisher, factor = attribution["publisher"], attribution["reported_factor"]
        text = {
            "zh": f"{publisher} 将本交易时段的股价变动归因于「{factor}」。",
            "en": f"{publisher} attributed the stock’s move in this session to “{factor}”.",
            "ko": f"{publisher}는 이번 거래 시간의 주가 변동을 ‘{factor}’의 영향으로 보도했습니다.",
        }[lang]
        return {"kind": "publisher_attribution", "text": text, "source_url": attribution["url"]}
    if event:
        publisher = event["publisher"]
        topic = next((words for pattern, words in _TOPICS if pattern.search(event["title"])), _OTHER_TOPIC)[lang]
        same_direction = {
            "zh": f"，同期与 {co_move['name']} 同向" if co_move else "",
            "en": f" while the stock and {co_move['name']} moved in the same direction" if co_move else "",
            "ko": f"주가와 {co_move['name']}이 같은 방향으로 움직였으며, " if co_move else "",
        }[lang]
        text = {
            "zh": f"{publisher} 在该时段报道了该公司的{topic}{same_direction}，现有证据只确认时间重合。",
            "en": f"{publisher} covered {topic} during the move’s observation window{same_direction}, establishing timing only.",
            "ko": f"{publisher}가 주가 변동 관측 구간에 {topic}을 보도했고, {same_direction}현재 확인되는 것은 시점의 일치입니다.",
        }[lang]
        return {"kind": "issuer_event", "text": text, "source_url": event["url"]}
    if co_move:
        name = co_move["name"]
        text = {
            "zh": f"个股与 {name} 在同一交易时段同向变动，原因仍缺少直接证据。",
            "en": f"The stock and {name} moved in the same direction during this period, with no directly verified cause.",
            "ko": f"같은 기간에 종목과 {name}이 같은 방향으로 움직였으며, 직접 확인된 원인은 없습니다.",
        }[lang]
        return {"kind": "co_movement", "text": text, "source_url": co_move["source_url"]}
    text = {
        "zh": "现有证据不足以说明这次价格变动的原因。",
        "en": "The available evidence does not establish what drove this price move.",
        "ko": "현재 증거만으로는 가격 변동의 원인을 확인할 수 없습니다.",
    }[lang]
    return {"kind": "unknown", "text": text, "source_url": None}


def build_stock_move_explanation(
    *, stock_code: str, stock_name: str, market_phase_summary: Mapping | None,
    context: Mapping | None, news_items: Iterable = (),
) -> dict:
    """Describe a coherent day move and contemporaneous evidence without assigning a cause."""
    context, phases = _mapping(context), _mapping(market_phase_summary)
    market = _text(phases.get("market"), 8)
    stock = _code(stock_code)
    phase = _text(phases.get("phase"), 32)
    report_at = _aware(phases.get("market_local_time"))
    language = _text(context.get("report_language") or _mapping(context.get("enhanced_context")).get("report_language"), 8)
    result = {
        "status": "unavailable", "reason": "missing_market_session", "market": market if market in MARKET_TIMEZONE else None,
        "stock_code": stock or None, "phase": phase if phase in _PHASES else "unknown",
        "session_date": None, "previous_session_date": None, "observed_at": None, "direction": None,
        "change_pct": None, "price": None, "previous_close": None, "currency": None, "basis": None,
        "price_basis": None, "source": None, "catalysts": [], "comparisons": [], "explanation": _explanation([], [], language),
    }
    if not stock or market not in MARKET_TIMEZONE or report_at is None or get_market_for_stock(stock_code) != market:
        return result
    local_report_at = get_market_now(market, current_time=report_at)
    session_day = _day(phases.get("session_date"))
    if session_day != local_report_at.date():
        return result
    observed = _quote_move(context, stock, market, local_report_at, phase, session_day)
    if observed is None:
        session = _sessions(market, _day(phases.get("effective_daily_bar_date")))
        if session is not None and session.close_at <= report_at:
            result["session_date"] = session.date.isoformat()
            result["previous_session_date"] = session.previous.isoformat()
            observed = _captured_prices(_mapping(context.get("technical_chart_snapshot")), stock, market, report_at, session)
            observed = observed or _saved_prices(context, stock, report_at, session)
    if observed is None:
        result["reason"] = "missing_comparable_prices"
        return result
    catalysts = _catalysts(news_items, stock_code, _text(stock_name, 160), observed)
    comparisons = _comparisons(context, market, observed)
    return {
        **result, "status": "available", "reason": None,
        "session_date": observed.sessions.date.isoformat(), "previous_session_date": observed.sessions.previous.isoformat(),
        "observed_at": get_market_now(market, current_time=observed.observed_at).isoformat(), "direction": _direction(observed.change_pct),
        "change_pct": observed.change_pct, "price": observed.price, "previous_close": observed.previous_close,
        "currency": observed.currency, "basis": observed.basis, "price_basis": observed.price_basis, "source": observed.source,
        "catalysts": catalysts, "comparisons": comparisons, "explanation": _explanation(catalysts, comparisons, language),
    }
