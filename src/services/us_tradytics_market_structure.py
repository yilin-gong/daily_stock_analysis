"""Constrain Tradytics evidence to one known completed US equity session."""

from datetime import date, datetime, timedelta, timezone
from math import isfinite
from zoneinfo import ZoneInfo

from data_provider.us_index_mapping import is_us_stock_code
from src.core.trading_calendar import get_trading_dates, get_trading_session_close
from src.services.us_earnings_calendar import earnings_symbol
from src.services.us_quarterly_earnings import _date, _instant

_NY = ZoneInfo("America/New_York")
_DARK_POOL_SESSIONS = 10
_DARK_POOL_LEVELS = 6
_FIELDS = {
    "options": ("options_flow", "options/flow/timeline", "options-flow/options-flow-timeline"),
    "gamma": ("dealer_gamma", "options/exposure", "options-positioning/options-exposure"),
    "darkpool": ("dark_pool", "darkpool/levels", "darkpool/darkpool-levels"),
}


def _provider_read(endpoint, **kwargs):
    from src.services.tradytics_client import read_tradytics

    return read_tradytics(endpoint, **kwargs)


def _session(cutoff: datetime) -> tuple[date, datetime] | None:
    # The Free tier serves the prior session. Explicit anchoring also protects
    # callers from receiving a partial current session on a different plan.
    end = cutoff.astimezone(_NY).date() - timedelta(days=1)
    sessions = get_trading_dates("us", end - timedelta(days=10), end)
    if sessions is None or not len(sessions):
        return None
    day = sessions[-1].date()
    close = get_trading_session_close("us", day)
    return (day, close) if close and close <= cutoff else None


def _params(section: str, code: str, day: date) -> dict:
    common = {"symbol": code, "date": day.isoformat()}
    if section == "options":
        # For daily timelines the documented from/to bounds include entire NY days.
        return {"symbol": code, "interval": "1d", "from": day.isoformat(), "to": day.isoformat()}
    if section == "gamma":
        return {**common, "greek": "gamma", "by": "strike", "limit": 1}
    return {**common, "window": _DARK_POOL_SESSIONS, "limit": _DARK_POOL_LEVELS}


def _value(value, *, minimum=None, maximum=None, strictly_positive=False):
    if type(value) not in (int, float):
        return None
    try:
        if not isfinite(value) or (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
            return None
    except OverflowError:
        return None
    return value if not strictly_positive or value > 0 else None


def _count(value, *, minimum=0):
    return value if type(value) is int and minimum <= value <= 10_000_000_000 else None


def _match_symbol(data: dict, code: str) -> bool:
    symbol = data.get("symbol")
    symbols = data.get("symbols")
    if symbol is not None and symbol != code:
        return False
    return symbols is None or symbols == [code]


def _options(data, meta: dict, code: str, day: date) -> tuple[dict, str | None]:
    if not isinstance(data, list):
        return {}, "invalid_provider_response"
    if any(meta.get(key) is not None and _date(meta[key]) != day for key in ("from", "to")):
        return {}, "provider_scope_mismatch"
    if not data:
        return {}, "no_data"
    if len(data) != 1 or not isinstance(row := data[0], dict):
        return {}, "provider_scope_mismatch"
    if _date(row.get("date")) != day or not _match_symbol(row, code):
        return {}, "provider_scope_mismatch"
    if row.get("time") is not None:
        bucket = _instant(row["time"])
        if bucket is None or bucket.astimezone(_NY).date() != day:
            return {}, "provider_scope_mismatch"
    result = {key: _value(row.get(key)) for key in
              ("call_premium_usd", "put_premium_usd", "net_premium_usd", "net_delta_usd")}
    result["put_call_ratio"] = _value(row.get("put_call_ratio"), minimum=0)
    result["prints"] = _count(row.get("prints"))
    if all(value is None for value in result.values()):
        return {}, "invalid_provider_response"
    return result, "incomplete_data" if any(result[key] is None for key in
                                              ("call_premium_usd", "put_premium_usd", "net_premium_usd", "prints")) else None


def _gamma(data, _meta: dict, code: str, day: date) -> tuple[dict, str | None]:
    if not isinstance(data, dict):
        return {}, "invalid_provider_response"
    if not data:
        return {}, "no_data"
    if (data.get("symbol") != code or _date(data.get("date")) != day
            or data.get("greek") != "gamma" or data.get("unit") != "usd_per_1pct_move"):
        return {}, "provider_scope_mismatch"
    levels = data.get("levels")
    levels = levels if isinstance(levels, dict) else {}
    result = {
        "spot": _value(data.get("spot"), strictly_positive=True),
        "net_gamma_usd_per_1pct": _value(data.get("total")),
        **{key: _value(levels.get(key), strictly_positive=True) for key in ("call_wall", "put_wall", "max_pain")},
        "gamma_flip": _value(levels.get("flip"), strictly_positive=True),
    }
    if all(result[key] is None for key in result if key != "spot"):
        return {}, "invalid_provider_response"
    return result, "incomplete_data" if result["net_gamma_usd_per_1pct"] is None or result["spot"] is None else None


def _dark_pool(data, meta: dict, code: str, day: date) -> tuple[dict, str | None]:
    if not isinstance(data, list):
        return {}, "invalid_provider_response"
    start, end = _date(meta.get("from")), _date(meta.get("to"))
    if (meta.get("to") is not None and end != day
            or meta.get("from") is not None and (start is None or not day - timedelta(days=28) <= start <= day)):
        return {}, "provider_scope_mismatch"
    result = {"from_date": start, "to_date": end, "window_sessions": _DARK_POOL_SESSIONS, "levels": []}
    if not data:
        return result, "no_data"
    levels = {}
    ambiguous = set()
    for row in data[:100]:
        if not isinstance(row, dict) or not _match_symbol(row, code):
            continue
        price = _value(row.get("price"), strictly_positive=True)
        dollars = _value(row.get("notional_usd"), strictly_positive=True)
        if price is None or dollars is None:
            continue
        low = _value(row.get("low"), strictly_positive=True)
        high = _value(row.get("high"), strictly_positive=True)
        if (low is not None and low > price) or (high is not None and high < price):
            continue
        level = {
            "price": price, "notional_usd": dollars, "low": low, "high": high,
            "prints": _count(row.get("prints"), minimum=1),
            "share": _value(row.get("share"), minimum=0, maximum=1),
            "distance_pct": _value(row.get("distance_pct")),
        }
        if levels.setdefault(price, level) != level:
            ambiguous.add(price)
    usable = [level for price, level in levels.items() if price not in ambiguous]
    if not usable:
        return {}, "invalid_provider_response"
    result["levels"] = sorted(usable, key=lambda row: (-row["notional_usd"], row["price"]))[:_DARK_POOL_LEVELS]
    return result, "incomplete_data" if start is None or end is None or len(usable) != len(data) else None


_PARSERS = {"options": _options, "gamma": _gamma, "darkpool": _dark_pool}


def _read_status(observation, historical: bool) -> tuple[str, str | None]:
    if historical:
        return "unavailable", "historical_snapshot_unavailable"
    if observation.status == "unconfigured":
        return "unconfigured", "not_configured"
    if observation.status == "quota":
        return "quota", "provider_quota"
    if observation.pending:
        return "pending", "pending"
    reason = "cache_miss" if observation.reason in (None, "cache_miss", "no_cached_observation") else "provider_unavailable"
    return "unavailable", reason


def _parse_observation(
    observation, *, section: str, code: str, day: date, close: datetime, cutoff: datetime, historical: bool,
) -> dict:
    payload = observation.data
    if not isinstance(payload, dict):
        status, reason = _read_status(observation, historical)
        return {"status": status, "reason": reason}
    data = payload.get("data")
    meta = payload.get("meta")
    meta = meta if isinstance(meta, dict) else {}
    if not _match_symbol(meta, code):
        return {"status": "unavailable", "reason": "provider_scope_mismatch"}

    seen = _instant(observation.observed_at)
    envelope_at = _instant(observation.as_of) or _instant(meta.get("as_of"))
    model_at = _instant(data.get("time")) if section == "gamma" and isinstance(data, dict) else None
    published = model_at if section == "gamma" else envelope_at
    if seen is None or not close <= seen <= cutoff:
        reason = "historical_snapshot_unavailable" if historical else "invalid_provider_response"
        return {"status": "unavailable", "reason": reason}
    if historical and published is None:
        return {"status": "unavailable", "reason": "historical_snapshot_unavailable"}
    if any(stamp and stamp > cutoff for stamp in (envelope_at, model_at)):
        reason = "historical_snapshot_unavailable" if historical else "provider_scope_mismatch"
        return {"status": "unavailable", "reason": reason}
    if (section != "gamma" and published and published < close
            or model_at and model_at.astimezone(_NY).date() < day):
        return {"status": "unavailable", "reason": "provider_scope_mismatch"}

    parsed, reason = _PARSERS[section](data, meta, code, day)
    if reason in ("invalid_provider_response", "provider_scope_mismatch"):
        return {"status": "unavailable", "reason": reason}
    result = {"session_date": day, "observed_at": seen, "data_as_of": published, **parsed}
    if observation.status == "stale":
        return {**result, "status": "stale", "reason": "cached_snapshot_stale"}
    if reason == "no_data":
        return {**result, "status": "empty", "reason": reason}
    if published is None:
        return {**result, "status": "partial", "reason": "missing_provider_timestamp"}
    if reason:
        return {**result, "status": "partial", "reason": reason}
    return {**result, "status": "ready", "reason": None}


def get_tradytics_market_structure(
    symbol: str, *, section: str, config=None, db_manager=None, now=None, as_of=None, refresh: bool = True,
) -> dict:
    """Read one section on demand. A saved-report read is always cache-only."""
    code = earnings_symbol(symbol) if isinstance(symbol, str) else ""
    checked = _instant(now) or datetime.now(timezone.utc)
    historical = as_of is not None
    cutoff = _instant(as_of) if historical else checked
    result = {"symbol": code, "market": "us", "checked_at": checked, "as_of": cutoff if historical else None}
    if not is_us_stock_code(code):
        return {**result, "status": "unavailable", "reason": "unsupported_symbol"}
    if cutoff is None or cutoff > checked:
        return {**result, "status": "unavailable", "reason": "missing_report_time"}
    session = _session(cutoff)
    if session is None:
        return {**result, "status": "unavailable", "reason": "session_unavailable"}
    day, close = session
    output_key, endpoint, docs = _FIELDS[section]
    # Tradytics' documented alias returns the same lookup for both Alphabet tickers.
    provider_code = "GOOGL" if code == "GOOG" else code
    observation = _provider_read(
        "/" + endpoint, params=_params(section, provider_code, day), config=config,
        db_manager=db_manager, refresh=refresh and not historical, as_of=cutoff if historical else None,
    )
    # The synchronous transport records its receipt after the request begins.
    if now is None:
        result["checked_at"] = datetime.now(timezone.utc)
        if not historical:
            cutoff = result["checked_at"]
    block = _parse_observation(observation, section=section, code=provider_code, day=day, close=close,
                               cutoff=cutoff, historical=historical)
    return {
        **result, "session_date": day, "status": block["status"], "reason": block["reason"],
        output_key: {"source": "tradytics", "source_url": f"https://tradytics.com/docs/{docs}",
                     "refresh_pending": bool(observation.pending) and not historical,
                     "provider_symbol": provider_code, **block},
    }
