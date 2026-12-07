"""Cumulative US regular-session candles stored separately from the rolling chart editions."""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from numbers import Real
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import select

from src.core.trading_calendar import get_trading_session_close, get_trading_session_open
from src.storage import DatabaseManager, ReportChartPriceWindow

logger = logging.getLogger(__name__)
_ET = ZoneInfo("America/New_York")
_PREFIX = "us-bar-archive-v2"
_LEGACY_PREFIX = "us-bar-archive-v1"
_FIELDS = ("open", "high", "low", "close", "volume")
_DAILY_PUBLICATION_DELAY = timedelta(minutes=15, seconds=30)
ChartInterval = Literal["1d", "1h"]
_BarKey = tuple[datetime, str, str]


@dataclass(frozen=True)
class ArchivedUsBar:
    timestamp: datetime
    ended_at: datetime
    source: str
    adjustment: str
    fetched_at: datetime
    cohort_at: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None

    @property
    def session(self) -> date:
        return self.timestamp.astimezone(_ET).date()

    def values(self) -> dict[str, float | None]:
        return {field: getattr(self, field) for field in _FIELDS}


def _timestamp(value: object) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
        if isinstance(stamp, datetime) and stamp.utcoffset() is not None:
            return stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    return None


def _number(value: object, *, allow_zero: bool = False) -> float | None:
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    try:
        result = float(value)
    except (ValueError, OverflowError):
        return None
    return result if isfinite(result) and (result > 0 or allow_zero and result == 0) else None


def chart_archive_bar(
    timestamp: object, ended_at: object, values: Mapping[str, object], *,
    source: str, adjustment: str, fetched_at: object, cohort_at: object = None,
) -> ArchivedUsBar | None:
    start, end, fetched = (_timestamp(value) for value in (timestamp, ended_at, fetched_at))
    if start is None or end is None or fetched is None or not start < end <= fetched:
        return None
    if not source or adjustment not in {"split", "split_dividend", "unadjusted"}:
        return None
    opening, high, low, close = (_number(values.get(field)) for field in _FIELDS[:4])
    if None in (opening, high, low, close) or not low <= min(opening, close) <= max(opening, close) <= high:
        return None
    cohort = _timestamp(cohort_at) if cohort_at is not None else fetched
    if cohort is None or cohort > fetched:
        return None
    return ArchivedUsBar(start, end, source, adjustment, fetched, cohort, opening, high, low, close,
                         _number(values.get("volume"), allow_zero=True))


def daily_chart_archive_bars(
    candles: Iterable[tuple[date, Mapping[str, object]]], *, source: str, adjustment: str, fetched_at: datetime,
    publication_delay: timedelta = _DAILY_PUBLICATION_DELAY,
) -> tuple[ArchivedUsBar, ...]:
    """Convert completed daily labels to their real regular-session UTC boundaries."""
    if fetched_at.utcoffset() is None:
        return ()
    result = []
    for day, values in candles:
        opening = get_trading_session_open("us", day)
        closing = get_trading_session_close("us", day)
        if closing is None or closing + publication_delay > fetched_at:
            continue
        if bar := chart_archive_bar(opening, closing, values, source=source, adjustment=adjustment, fetched_at=fetched_at):
            result.append(bar)
    return tuple(result)


def _key(symbol: str, interval: ChartInterval, day: date, *, prefix: str = _PREFIX) -> str:
    return f"{prefix}:{symbol}:{interval}:{day:%Y-%m}"


def _months(first: date, last: date) -> Iterable[date]:
    month = first.replace(day=1)
    while month <= last:
        yield month
        if month.year == last.year and month.month == last.month:
            break
        month = date(month.year + (month.month == 12), month.month % 12 + 1, 1)


def _bar_key(bar: ArchivedUsBar) -> _BarKey:
    return bar.timestamp, bar.source, bar.adjustment


def _decode(payload: str | None) -> dict[_BarKey, ArchivedUsBar]:
    try:
        rows = json.loads(payload or "[]")
        if not isinstance(rows, list):
            return {}
        result = {}
        for start, end, source, adjustment, fetched, cohort, *ohlcv in rows:
            if not isinstance(source, str) or not isinstance(adjustment, str) or len(ohlcv) != len(_FIELDS):
                continue
            if bar := chart_archive_bar(start, end, dict(zip(_FIELDS, ohlcv, strict=True)), source=source,
                                        adjustment=adjustment, fetched_at=fetched, cohort_at=cohort):
                result[_bar_key(bar)] = bar
        return result
    except (TypeError, ValueError):
        return {}


def _encode(bars: Iterable[ArchivedUsBar]) -> str:
    return json.dumps([
        [bar.timestamp.isoformat(), bar.ended_at.isoformat(), bar.source, bar.adjustment, bar.fetched_at.isoformat(),
         bar.cohort_at.isoformat(),
         *(getattr(bar, name) for name in _FIELDS)]
        for bar in sorted(bars, key=_bar_key)
    ], separators=(",", ":"), allow_nan=False)


def _merge_partitions(target: dict[_BarKey, ArchivedUsBar], payload: str | None) -> None:
    for key, bar in _decode(payload).items():
        previous = target.get(key)
        if previous is None or bar.fetched_at >= previous.fetched_at:
            target[key] = bar


def save_us_chart_bars(
    db: DatabaseManager, interval: ChartInterval, candles: Mapping[str, Sequence[ArchivedUsBar]],
) -> bool:
    """Upsert newer observations by timestamp, provider and adjustment in permanent partitions."""
    from src.services.alpaca_volume_data import alpaca_volume_symbol

    additions: dict[tuple[str, str, str, datetime], list[ArchivedUsBar]] = defaultdict(list)
    keys = set()
    for code, bars in candles.items():
        if symbol := alpaca_volume_symbol(code):
            for bar in bars:
                additions[(symbol, bar.source, bar.adjustment, bar.fetched_at)].append(bar)
                keys.add(_key(symbol, interval, bar.session))
    if not additions:
        return False

    def write(session):
        ordered_keys = sorted(keys)
        legacy_keys = {key: _LEGACY_PREFIX + key.removeprefix(_PREFIX) for key in ordered_keys}
        current = {}
        all_keys = ordered_keys + list(legacy_keys.values())
        for offset in range(0, len(all_keys), 300):
            batch = all_keys[offset:offset + 300]
            current.update((row.cache_key, row) for row in session.scalars(select(ReportChartPriceWindow).where(
                ReportChartPriceWindow.cache_key.in_(batch),
            ).with_for_update()))
        saved: dict[str, dict[_BarKey, ArchivedUsBar]] = {}
        for key in ordered_keys:
            partition: dict[_BarKey, ArchivedUsBar] = {}
            for existing_key in (legacy_keys[key], key):
                if (existing := current.get(existing_key)) is not None:
                    _merge_partitions(partition, existing.payload)
            saved[key] = partition
        for (symbol, _, _, fetched), batch in additions.items():
            unique = {}
            conflicts = set()
            for bar in batch:
                if unique.setdefault(bar.timestamp, bar) != bar:
                    conflicts.add(bar.timestamp)
            updates = [
                (saved[_key(symbol, interval, bar.session)], bar)
                for bar in unique.values() if bar.timestamp not in conflicts
            ]
            overlap = [(old, bar) for partition, bar in updates if (old := partition.get(_bar_key(bar))) is not None]
            # A full unchanged overlap proves these prices share the previous
            # basis. A revised OHLC or multiple old bases establishes a new edition.
            epochs = {old.cohort_at for old, _ in overlap}
            coherent = len(epochs) == 1 and all(
                old.ended_at == new.ended_at and all(getattr(old, field) == getattr(new, field) for field in _FIELDS[:4])
                for old, new in overlap
            )
            cohort = min(fetched, next(iter(epochs))) if coherent else fetched
            for partition, bar in updates:
                key = _bar_key(bar)
                old = partition.get(key)
                if old is None or bar.fetched_at > old.fetched_at:
                    # A newer provider edition can explicitly withdraw volume or
                    # correct OHLC. Never carry values from an earlier edition.
                    partition[key] = replace(bar, cohort_at=cohort)
        for key, partition in saved.items():
            payload = _encode(partition.values())
            if (row := current.get(key)) is None:
                session.add(ReportChartPriceWindow(cache_key=key, payload=payload))
            elif row.payload != payload:
                row.payload = payload

    try:
        db._run_write_transaction("save_us_chart_bars", write)
        return True
    except Exception as exc:
        logger.info("U.S. chart archive write unavailable (%s)", type(exc).__name__)
        return False


def read_us_chart_bars(
    db: DatabaseManager, code: str, interval: ChartInterval, first: date, last: date,
) -> tuple[ArchivedUsBar, ...]:
    """Read stored exchange dates directly, independently of report-window caches and expiry."""
    from src.services.alpaca_volume_data import alpaca_volume_symbol

    symbol = alpaca_volume_symbol(code)
    if not symbol or first > last:
        return ()
    result: dict[_BarKey, ArchivedUsBar] = {}
    try:
        with db.get_session() as session:
            months = tuple(_months(first, last))
            keys = [_key(symbol, interval, month, prefix=prefix) for prefix in (_LEGACY_PREFIX, _PREFIX) for month in months]
            for offset in range(0, len(keys), 300):
                batch = keys[offset:offset + 300]
                payloads = dict(session.execute(select(ReportChartPriceWindow.cache_key, ReportChartPriceWindow.payload).where(
                    ReportChartPriceWindow.cache_key.in_(batch),
                )).all())
                for key in batch:
                    _merge_partitions(result, payloads.get(key))
    except Exception as exc:
        logger.debug("U.S. chart archive read unavailable (%s)", type(exc).__name__)
        return ()
    return tuple(sorted((bar for bar in result.values() if first <= bar.session <= last), key=_bar_key))


def chart_archive_editions(bars: Iterable[ArchivedUsBar]) -> Iterable[list[ArchivedUsBar]]:
    """Never calculate a contiguous study by stitching independently adjusted retrievals."""
    editions: dict[tuple[str, str, datetime | None], list[ArchivedUsBar]] = defaultdict(list)
    for bar in bars:
        revision = None if bar.adjustment == "unadjusted" else bar.cohort_at
        editions[(bar.source, bar.adjustment, revision)].append(bar)
    return editions.values()
