"""Bounded, completed-session U.S. screening data from the existing Yahoo provider."""

from __future__ import annotations

import hashlib
import logging
import math
import threading
import time
from collections.abc import Iterable
from copy import copy
from datetime import date, datetime, timedelta, timezone
from numbers import Real
from statistics import mean, stdev

import pandas as pd

from data_provider.us_index_mapping import is_us_stock_code
from src.core import trading_calendar
from src.services.screening.snapshot_us import fetch_us_universe


logger = logging.getLogger(__name__)
_MAX_TICKERS = 60
_MAX_WORKERS = 4
_REQUEST_TIMEOUT_SECONDS = 8
_CACHE_TTL_SECONDS = 600
_LEGACY_LOOKBACK = timedelta(days=45)
_LONGEST_WINDOW = 252
_SIGNAL_FIELDS = (
    "momentum_6_1_pct", "distance_52w_high_pct", "breakout_prior_20d_pct",
    "prior_20d_volume_ratio", "volatility_63d_pct",
)
_SNAPSHOT_SOURCE = "yfinance_us_daily"
_SNAPSHOT_LOCK = threading.Lock()
_LAST_SNAPSHOT: tuple[tuple[date, tuple[str, ...]], float, pd.DataFrame] | None = None

# Fixed observational thresholds. Relative volume is unusual activity, not the direction of the move.
_BASIC_RISK_RULES = (
    ("daily_drop", "lte", "pct", -5.0, -10.0),
    ("volume_spike", "gte", "ratio", 3.0, 5.0),
    ("high_volatility", "gte", "pct", 45.0, 75.0),
)


def _completed_sessions(now: datetime) -> tuple[date, date]:
    if not trading_calendar._XCALS_AVAILABLE:
        raise RuntimeError("The NYSE calendar is unavailable for U.S. screening.")
    try:
        calendar = trading_calendar.xcals.get_calendar(trading_calendar.MARKET_EXCHANGE["us"])
        local_date = trading_calendar.get_market_now("us", current_time=now).date()
        latest = calendar.date_to_session(local_date, direction="previous")
        if now < calendar.session_close(latest):
            latest = calendar.previous_session(latest)
        return latest.date(), calendar.previous_session(latest).date()
    except (AttributeError, TypeError, ValueError) as exc:
        raise RuntimeError("Could not verify the latest completed NYSE session.") from exc


def _candidate_tickers(watchlist: list[str]) -> tuple[str, ...]:
    candidates: dict[str, None] = {}
    for item in [*watchlist, *fetch_us_universe("default")]:
        ticker = item.strip().upper().removesuffix(".US").replace("-", ".")
        if is_us_stock_code(ticker):
            candidates[ticker.replace(".", "-")] = None
        if len(candidates) == _MAX_TICKERS:
            break
    return tuple(candidates)


def _lookback_sessions(as_of: date) -> tuple[date, ...]:
    labels = trading_calendar.get_trading_dates("us", as_of - timedelta(days=400), as_of)
    if labels is None or len(labels) == 0 or labels[-1].date() != as_of:
        return ()
    return tuple(label.date() for label in labels[-_LONGEST_WINDOW:])


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    try:
        value = float(value)
    except (OverflowError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _window_values(
    frame: pd.DataFrame, sessions: tuple[date, ...], column: str, length: int, *, allow_zero: bool = False,
) -> tuple[float, ...] | None:
    if len(sessions) != length or column not in frame.columns:
        return None
    values = []
    for raw in frame[column].reindex(sessions):
        value = _finite(raw)
        if value is None or value < 0 or (value == 0 and not allow_zero):
            return None
        values.append(value)
    return tuple(values)


def _screening_signals(frame: pd.DataFrame, sessions: tuple[date, ...]) -> dict[str, float | None]:
    signals: dict[str, float | None] = dict.fromkeys(_SIGNAL_FIELDS)
    # 126 sessions ago through 21 sessions ago, excluding the most recent month.
    if closes := _window_values(frame, sessions[-127:-21], "Close", 106):
        signals["momentum_6_1_pct"] = (closes[-1] / closes[0] - 1) * 100

    close = _window_values(frame, sessions[-1:], "Close", 1)
    if close and (highs := _window_values(frame, sessions[-_LONGEST_WINDOW:], "High", _LONGEST_WINDOW)):
        if highs[-1] >= close[0] or math.isclose(highs[-1], close[0], rel_tol=1e-12):
            signals["distance_52w_high_pct"] = (close[0] / max(close[0], max(highs)) - 1) * 100
    if close and (highs := _window_values(frame, sessions[-21:-1], "High", 20)):
        signals["breakout_prior_20d_pct"] = (close[0] / max(highs) - 1) * 100

    if volumes := _window_values(frame, sessions[-21:], "Volume", 21):
        # Yahoo verifies adjusted prices across splits, but not a comparable share-volume basis.
        splits = _window_values(frame, sessions[-21:], "Stock Splits", 21, allow_zero=True)
        if splits and all(ratio in (0, 1) for ratio in splits):
            signals["prior_20d_volume_ratio"] = volumes[-1] / mean(volumes[:-1])

    if closes := _window_values(frame, sessions[-64:], "Close", 64):
        returns = [later / earlier - 1 for earlier, later in zip(closes[:-1], closes[1:], strict=True)]
        if all(math.isfinite(daily_return) for daily_return in returns):
            signals["volatility_63d_pct"] = stdev(returns) * math.sqrt(_LONGEST_WINDOW) * 100
    return {key: _finite(value) for key, value in signals.items()}


def _quoted_row(
    day_bars: pd.DataFrame, ticker: str, as_of: date, previous_session: date, sessions: tuple[date, ...] = (),
) -> dict | None:
    if day_bars.empty or not {"Close", "Volume"} <= set(day_bars.columns):
        return None
    dated = day_bars.copy()
    dated.index = pd.DatetimeIndex(dated.index).date
    frame = dated.loc[~dated.index.duplicated(keep="last")].sort_index()
    if as_of not in frame.index or previous_session not in frame.index:
        return None

    try:
        close = float(frame.at[as_of, "Close"])
        previous_close = float(frame.at[previous_session, "Close"])
        volume = float(frame.at[as_of, "Volume"])
    except (TypeError, ValueError):
        return None
    if any(not math.isfinite(value) or value <= 0 for value in (close, previous_close, volume)):
        return None
    amount = close * volume
    change_pct = (close / previous_close - 1) * 100
    if not (math.isfinite(amount) and math.isfinite(change_pct)):
        return None
    # Preserve the original limited legacy estimate after extending the provider request.
    legacy_window = (frame.index >= as_of - _LEGACY_LOOKBACK) & (frame.index < as_of)
    prior_volume = pd.to_numeric(frame.loc[legacy_window, "Volume"], errors="coerce")
    prior_volume = prior_volume.loc[(prior_volume > 0) & (prior_volume < float("inf"))].tail(20)
    volume_ratio = volume / float(prior_volume.mean()) if len(prior_volume) >= 5 else None
    # Duplicate dated observations cannot establish an exact input to a new signal.
    signals = _screening_signals(dated.loc[~dated.index.duplicated(keep=False)], sessions)
    available_signals = {key: value for key, value in signals.items() if value is not None}

    return {
        "code": ticker.replace("-", "."),
        "name": ticker.replace("-", "."),
        "price": close,
        "change_pct": change_pct,
        "amount": amount,
        "volume_ratio": volume_ratio if volume_ratio is None or math.isfinite(volume_ratio) else None,
        **signals,
        "daily_observation": {
            "source": _SNAPSHOT_SOURCE,
            "session_date": as_of.isoformat(),
            "adjusted_close": close,
            "change_pct": change_pct,
            "estimated_dollar_volume": amount,
            **({"signals": available_signals} if available_signals else {}),
        },
    }


def completed_us_daily_observation(value: object) -> dict | None:
    """Validate evidence after it has crossed the screening pipeline boundary."""
    if not isinstance(value, dict) or value.get("source") != _SNAPSHOT_SOURCE:
        return None
    session = value.get("session_date")
    if not isinstance(session, str):
        return None
    try:
        if date.fromisoformat(session).isoformat() != session:
            return None
    except ValueError:
        return None
    fields = ("adjusted_close", "change_pct", "estimated_dollar_volume")
    metrics = {key: value.get(key) for key in fields}
    if any(type(number) not in (int, float) or _finite(number) is None for number in metrics.values()):
        return None
    if metrics["adjusted_close"] <= 0 or metrics["estimated_dollar_volume"] <= 0:
        return None
    result = {"source": _SNAPSHOT_SOURCE, "session_date": session, **metrics}
    if isinstance(signals := value.get("signals"), dict):
        confirmed = {key: number for key in _SIGNAL_FIELDS
                     if type(number := signals.get(key)) in (int, float) and _finite(number) is not None}
        if confirmed:
            result["signals"] = confirmed
    return result


def us_basic_risk(stock_code: object, observation: object, *, snapshot_session: object) -> dict:
    """Observe completed-session market risk without introducing any ranking inputs."""
    ticker = stock_code.strip().upper().removesuffix(".US").replace("-", ".") if isinstance(stock_code, str) else ""
    evidence = completed_us_daily_observation(observation)
    if evidence is None or evidence["session_date"] != snapshot_session or not is_us_stock_code(ticker):
        evidence = None
    if evidence is not None:
        closed_at = trading_calendar.get_trading_session_close("us", date.fromisoformat(evidence["session_date"]))
        if closed_at is None or closed_at > datetime.now(timezone.utc):
            evidence = None

    signals = evidence.get("signals", {}) if evidence else {}
    change = evidence["change_pct"] if evidence else None
    volume = signals.get("prior_20d_volume_ratio")
    volatility = signals.get("volatility_63d_pct")
    values = {
        "daily_drop": change if change is not None and change > -100 else None,
        "volume_spike": volume if volume is not None and volume > 0 else None,
        "high_volatility": volatility if volatility is not None and volatility >= 0 else None,
    }
    missing = [code for code, value in values.items() if value is None]
    required = len(_BASIC_RISK_RULES)
    measured = required - len(missing)
    status = "evaluated" if measured == required else "partial" if measured else "unavailable"
    flags = []
    for code, comparison, unit, moderate, severe in _BASIC_RISK_RULES:
        value = values[code]
        if value is None:
            continue
        reached_moderate = value <= moderate if comparison == "lte" else value >= moderate
        if reached_moderate:
            reached_severe = value <= severe if comparison == "lte" else value >= severe
            flags.append({
                "code": code, "level": "high" if reached_severe else "medium", "value": value,
                "threshold": severe if reached_severe else moderate, "comparison": comparison, "unit": unit,
            })
    level = ("high" if any(flag["level"] == "high" for flag in flags) else "medium") if flags else (
        "low" if status == "evaluated" else None
    )
    return {
        "status": status, "level": level,
        "session_date": evidence["session_date"] if evidence else None,
        "source": evidence["source"] if evidence else None,
        "source_url": f"https://finance.yahoo.com/quote/{ticker.replace('.', '-')}/history/" if evidence else None,
        "coverage": {"measured": measured, "required": required, "missing": missing},
        "period": {"daily_change_sessions": 1, "volume_baseline_sessions": 20, "volatility_sessions": 63},
        "flags": flags,
    }


def _membership_fingerprint(symbols: Iterable[str]) -> str:
    canonical = sorted({symbol.upper().replace("-", ".") for symbol in symbols})
    return hashlib.sha256("\n".join(canonical).encode("ascii")).hexdigest()


def _download(tickers: tuple[str, ...], as_of: date, previous_session: date) -> pd.DataFrame:
    import yfinance as yf

    sessions = _lookback_sessions(as_of)
    start = min(as_of - _LEGACY_LOOKBACK, sessions[0]) if sessions else as_of - _LEGACY_LOOKBACK
    try:
        history = yf.download(
            list(tickers),
            start=start.isoformat(),
            end=(as_of + timedelta(days=1)).isoformat(),
            interval="1d",
            group_by="ticker",
            auto_adjust=True,
            actions=True,
            progress=False,
            threads=_MAX_WORKERS,
            timeout=_REQUEST_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        raise RuntimeError("Yahoo Finance could not load U.S. daily bars.") from exc
    if history is None or history.empty:
        raise RuntimeError(f"Yahoo Finance has no U.S. daily bars for completed session {as_of.isoformat()}.")

    columns = history.columns
    rows = []
    for ticker in tickers:
        if isinstance(columns, pd.MultiIndex):
            if ticker not in columns.get_level_values(0):
                continue
            bars = history[ticker]
        elif len(tickers) == 1:
            bars = history
        else:
            continue
        row = _quoted_row(bars, ticker, as_of, previous_session, sessions)
        if row is not None:
            rows.append(row)

    if not rows:
        raise RuntimeError(f"No U.S. candidates had both required daily bars through {as_of.isoformat()}.")
    snapshot = pd.DataFrame(rows)
    snapshot.attrs.update({
        "snapshot_source": _SNAPSHOT_SOURCE,
        "snapshot_as_of": as_of.isoformat(),
        "snapshot_universe_count": len(tickers),
        "snapshot_universe_fingerprint": _membership_fingerprint(tickers),
        "snapshot_coverage_fingerprint": _membership_fingerprint(row["code"] for row in rows),
    })
    logger.info("U.S. screening daily snapshot session=%s requested=%d available=%d", as_of, len(tickers), len(rows))
    return snapshot


def fetch_us_watchlist_snapshot() -> pd.DataFrame:
    """Read the current watchlist and screen the last completed NYSE session."""
    from src.config import get_config

    global _LAST_SNAPSHOT
    config = copy(get_config())
    config.refresh_stock_list()
    tickers = _candidate_tickers(config.stock_list)
    as_of, previous_session = _completed_sessions(datetime.now(timezone.utc))
    key = (as_of, tickers)
    if not _SNAPSHOT_LOCK.acquire(timeout=5):
        raise RuntimeError("A U.S. screening snapshot is already being refreshed. Please try again shortly.")
    try:
        cached = _LAST_SNAPSHOT
        if cached is not None and cached[0] == key and time.monotonic() - cached[1] < _CACHE_TTL_SECONDS:
            return cached[2].copy(deep=True)
        snapshot = _download(tickers, as_of, previous_session)
        _LAST_SNAPSHOT = (key, time.monotonic(), snapshot)
        return snapshot.copy(deep=True)
    finally:
        _SNAPSHOT_LOCK.release()
