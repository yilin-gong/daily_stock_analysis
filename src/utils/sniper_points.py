# -*- coding: utf-8 -*-
"""Helpers for parsing report sniper-point price values."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any, Dict, Optional
from unicodedata import normalize


SNIPER_KEYS = ("ideal_buy", "secondary_buy", "stop_loss", "take_profit")


_CURRENCY_CODES = r"(?:AUD|USD|HKD|CNY|RMB|JPY|KRW|TWD|EUR|GBP|CAD|SGD)"
_CURRENCY_PREFIX = rf"(?:(?:HK|US|NT|AU|CA|A|C|S)\$|[¥$₩€£]|人民币|(?<![A-Za-z]){_CURRENCY_CODES})"
_CURRENCY_SUFFIX = (
    rf"(?:{_CURRENCY_CODES}\b|港元|港币|港幣|美元|美金|澳元|澳币|日元|日圓|"
    r"韩元|韓元|新台币|新臺幣|台币|臺幣|人民币|元|円|원|dollars?\b|¢)"
)
_CURRENCY_BEFORE_RE = re.compile(rf"{_CURRENCY_PREFIX}\s*$", re.IGNORECASE)
_CURRENCY_AFTER_RE = re.compile(rf"^\s*{_CURRENCY_SUFFIX}", re.IGNORECASE)
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d*)?|\.\d+"
# A comma between digits belongs to the token, even when the grouping is invalid.
_NUMBER = rf"(?<!\d,)(?:{_NUMBER})(?:[eE][+-]?\d+)?(?!,\d)"
_PRICE_RE = re.compile(
    rf"(?<![.\d])(?P<first>{_NUMBER})"
    rf"(?:(?:\s*(?P<first_unit>{_CURRENCY_SUFFIX}))?(?P<separator>\s*[-−–—~/至到:]\s*)"
    rf"(?P<second_currency>{_CURRENCY_PREFIX})?\s*(?P<second>[-−+]?{_NUMBER}))?(?![.\d])",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    r"(?<!\d)(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}/\d{1,2}/\d{4}|"
    r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*[日号號])(?!\d)"
)
_PAREN_NOTE_RE = re.compile(r"\([^()]*\)")
_INDICATOR_PARAMETERS_RE = re.compile(
    r"(?<![A-Za-z])(MA|EMA|SMA|WMA|BOLL|RSI|KDJ|MACD|WR|BIAS|CCI|ATR)"
    r"\s*\(\s*\d+(?:\.\d+)?(?:\s*[,/、]\s*\d+(?:\.\d+)?)*\s*\)",
    re.IGNORECASE,
)
_INDICATOR_PERIOD_RE = re.compile(
    r"(?<![A-Za-z])(?:(?P<level>MA|EMA|SMA|WMA|BOLL|T\+|M)|RSI|KDJ|MACD|WR|BIAS|CCI|ATR|乖离率)"
    r"(?:\s*\d+\s*/\s*)*\s*(?:\(\s*)?$",
    re.IGNORECASE,
)
_INDICATOR_READING_RE = re.compile(
    r"(?<![A-Za-z])(?:RSI|CCI|WR|KDJ|BIAS|MACD|ATR|乖离率|相对强弱指数)"
    r"\s*(?:\d+|\(\s*\d+\s*\))?\s*"
    r"(?:(?:histogram|signal|line|柱线|柱值|读数|柱)\s*)?"
    r"(?:(?:rises?|falls?|cross(?:es)?|moves?|is|reads?)\s+)?"
    r"(?:[<>=≤≥:]+|低于|小于|高于|大于|超过|为|below|above|under|over|at)?\s*$",
    re.IGNORECASE,
)
_NON_PRICE_BEFORE_RE = re.compile(
    r"(?:百分之\s*(?:约|約)?|第|回调|回撤|最大回撤|风险预算|仓位(?:比例|上限)?|持仓比例|"
    r"\b(?:position(?:\s+(?:size|sizing|weight|allocation))?|drawdown|risk\s+budget|allocation|exposure))"
    rf"\s*(?:(?:is|of|at|to|为|是|在|约|控制在|降至|设为|最多|超过)\s*)?"
    rf"\s*[:=<>≤≥]?\s*(?:{_CURRENCY_PREFIX})?\s*$",
    re.IGNORECASE,
)
_NON_PRICE_AFTER_RE = re.compile(
    r"^\s*(?:[%‰]|percent(?:age)?\b|pct\b|bps?\b|倍|批|次|档|份|笔|步|股|手|"
    r"[年月日号號]|个交易日|根\s*K线|(?:trading\s+)?days?\b|weeks?\b|months?\b|years?\b|"
    r"times?\b|x\b|tranches?\b|batches?\b|lots?\b|steps?\b|parts?\b|shares?\b|contracts?\b)",
    re.IGNORECASE,
)
_REFERENCE_PRICE_RE = re.compile(
    r"(?:(?:current|latest|last|market|reference)\s+price|(?:previous|prior)\s+close|"
    r"当前价(?:格)?|目前价(?:格)?|现价|参考价(?:格)?|昨收(?:价)?)"
    r"\s*(?:(?:is|of|at|为|是|在|约|大约)\s*)?\s*[:=]?\s*"
    rf"(?:(?:about|around|approx(?:imately)?|约|大约)\s*)?(?:{_CURRENCY_PREFIX})?\s*$",
    re.IGNORECASE,
)
_RATIO_LABEL_RE = re.compile(
    r"(?:R\s*/\s*R|risk\s*[-/]?\s*reward|reward\s*[-/]?\s*risk|ratio|回报比|收益比|盈亏比|比率)"
    r"\s*:?\s*$",
    re.IGNORECASE,
)
_NEGATIVE_PRICE_RE = re.compile(
    rf"(?:^|[\s:=<>≤≥(,;])[-−]\s*(?:{_CURRENCY_PREFIX})?\s*$|{_CURRENCY_PREFIX}\s*[-−]\s*$",
    re.IGNORECASE,
)


def _positive_price(value: int | float | str) -> Optional[float]:
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _extract_price(text: str) -> Optional[float]:
    last_price = None
    last_currency_price = None

    for match in _PRICE_RE.finditer(_DATE_RE.sub(" ", text)):
        # Limit context to the candidate's own label and immediate qualifiers.
        prefix = match.string[max(0, match.start() - 80):match.start()]
        suffix = match.string[match.end():match.end() + 80]
        if (
            _INDICATOR_READING_RE.search(prefix)
            or _NON_PRICE_BEFORE_RE.search(prefix)
            or _NON_PRICE_AFTER_RE.match(suffix)
            or _REFERENCE_PRICE_RE.search(prefix)
            or _RATIO_LABEL_RE.search(prefix)
            or _NEGATIVE_PRICE_RE.search(prefix)
        ):
            continue

        separator_text = match["separator"] or ""
        separator = separator_text.strip()
        indicator = _INDICATOR_PERIOD_RE.search(prefix)
        if indicator:
            # The period is metadata, while "MA20: 185.50" names a price level.
            spaced_dash = separator in {"-", "–", "—"} and separator_text.startswith(" ")
            if not indicator["level"] or (separator != ":" and not spaced_dash):
                continue
        elif separator == ":":
            continue
        currency_before = _CURRENCY_BEFORE_RE.search(prefix)
        if not indicator and prefix and prefix[-1].isascii() and prefix[-1].isalnum() and not currency_before:
            continue

        currency_after = _CURRENCY_AFTER_RE.match(suffix)
        has_currency = bool(
            currency_before or currency_after or match["first_unit"] or match["second_currency"]
        )
        if separator == "/" and not has_currency:
            continue

        price = _positive_price((match["second"] or match["first"]).replace(",", ""))
        if price is None:
            continue
        if currency_after and currency_after.group().strip() == "¢":
            price /= 100
        if price <= 0:
            continue
        if has_currency:
            last_currency_price = price
        else:
            last_price = price

    return last_currency_price if last_currency_price is not None else last_price


def parse_sniper_value(value: Any) -> Optional[float]:
    """Parse a report's positive price or the final endpoint of a price range."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return _positive_price(value)
    if not isinstance(value, str):
        return None

    text = normalize("NFKC", value).strip()
    # Keep legacy plain numeric forms, including exponent notation.
    try:
        parsed = float(text)
    except ValueError:
        parsed = None
    if parsed is not None:
        return _positive_price(parsed)

    text = _INDICATOR_PARAMETERS_RE.sub(r"\1", text)
    main_text = _PAREN_NOTE_RE.sub(" ", text).split("(", 1)[0]
    main_price = _extract_price(main_text)
    if main_price is not None:
        return main_price
    # A balanced note can state the price itself, as in "跌破前低（48元）".
    return _extract_price(text) if _PAREN_NOTE_RE.search(text) else None


def extract_sniper_points(result: Any) -> Dict[str, Optional[float]]:
    """Extract normalized sniper-point prices from a completed analysis result."""

    raw_points: Mapping[str, Any] = {}

    if hasattr(result, "get_sniper_points"):
        candidate = result.get_sniper_points() or {}
        if isinstance(candidate, Mapping):
            raw_points = candidate

    if not _has_any_sniper_value(raw_points):
        dashboard = getattr(result, "dashboard", None)
        if isinstance(dashboard, Mapping):
            raw_points = find_sniper_points(dashboard) or raw_points

    if not _has_any_sniper_value(raw_points):
        raw_response = getattr(result, "raw_response", None)
        if isinstance(raw_response, Mapping):
            raw_points = find_sniper_points(raw_response) or raw_points

    return {key: parse_sniper_value(raw_points.get(key)) for key in SNIPER_KEYS}


def _has_any_sniper_value(points: Mapping[str, Any]) -> bool:
    return any(points.get(key) not in (None, "") for key in SNIPER_KEYS)


def find_sniper_points(data: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    if not isinstance(data, Mapping):
        return None

    if any(key in data for key in SNIPER_KEYS):
        return data

    sniper_points = data.get("sniper_points")
    if isinstance(sniper_points, Mapping) and sniper_points:
        return sniper_points

    battle_plan = data.get("battle_plan")
    if isinstance(battle_plan, Mapping):
        sniper_points = battle_plan.get("sniper_points")
        if isinstance(sniper_points, Mapping) and sniper_points:
            return sniper_points

    inner_dashboard = data.get("dashboard")
    if isinstance(inner_dashboard, Mapping):
        found = find_sniper_points(inner_dashboard)
        if found:
            return found

    return None
