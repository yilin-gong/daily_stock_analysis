"""Durable provider chart windows using the analysis database's own storage."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from time import time
from typing import Callable, TypeVar
from uuid import uuid4

from sqlalchemy import delete
from sqlalchemy.orm import Session

from src.storage import DatabaseManager, ReportChartPriceWindow

logger = logging.getLogger(__name__)

_LEASE_SECONDS = 45
_PARTIAL_TTL_SECONDS = 1800
_FAILED_REFRESH_COOLDOWN_SECONDS = 5
_WRITE_LOCK_TIMEOUT_MS = 200
_MAX_PAYLOAD_LENGTH = 131_072
_T = TypeVar("_T")


@dataclass(frozen=True)
class CachedChartPrices:
    payload: str
    saved_at: float
    expires_at: float | None

    def is_fresh(self) -> bool:
        return self.expires_at is None or self.expires_at > time()


@dataclass(frozen=True)
class ChartPriceClaim:
    token: str | None = None
    cached: CachedChartPrices | None = None
    pending: bool = False


def _read_prices(row: ReportChartPriceWindow | None) -> CachedChartPrices | None:
    if not row or not row.payload or row.saved_at is None:
        return None
    return CachedChartPrices(row.payload, row.saved_at, row.expires_at)


def _write(db: DatabaseManager, operation: Callable[[Session], _T]) -> _T:
    """Keep optional cache locking short and release the DB before any I/O."""
    with db.get_session() as session:
        connection = session.connection()
        if connection.dialect.name == "sqlite":
            previous_timeout = int(connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one())
            connection.exec_driver_sql(f"PRAGMA busy_timeout = {_WRITE_LOCK_TIMEOUT_MS}")
            try:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            finally:
                connection.exec_driver_sql(f"PRAGMA busy_timeout = {previous_timeout}")
        value = operation(session)
        session.commit()
        return value


def read_chart_prices(db: DatabaseManager, key: str) -> CachedChartPrices | None:
    """Read scoped prices, including an expired partial for a truthful fallback."""
    try:
        with db.get_session() as session:
            return _read_prices(session.get(ReportChartPriceWindow, key))
    except Exception as exc:
        logger.debug("Chart price cache read unavailable (%s)", type(exc).__name__)
        return None


def claim_chart_prices(
    db: DatabaseManager, key: str, *, invalid_saved_at: float | None = None,
) -> ChartPriceClaim:
    """Return a reusable edition, a short lease, or another worker's pending state."""
    def claim(session: Session) -> ChartPriceClaim:
        row = session.get(ReportChartPriceWindow, key, with_for_update=True)
        cached = _read_prices(row)
        if cached is not None and cached.saved_at != invalid_saved_at and cached.is_fresh():
            return ChartPriceClaim(cached=cached)
        now = time()
        if row is None:
            row = ReportChartPriceWindow(cache_key=key)
            session.add(row)
        elif row.lease_until is not None and row.lease_until > now:
            return ChartPriceClaim(pending=True)
        token = uuid4().hex
        row.lease_token = token
        row.lease_until = now + _LEASE_SECONDS
        session.execute(delete(ReportChartPriceWindow).where(
            ReportChartPriceWindow.cache_key != key,
            ReportChartPriceWindow.payload.is_(None),
            ReportChartPriceWindow.lease_until <= now,
        ))
        return ChartPriceClaim(token=token)

    try:
        return _write(db, claim)
    except Exception as exc:
        logger.debug("Chart price cache lease unavailable (%s)", type(exc).__name__)
        return ChartPriceClaim()


def finish_chart_prices(
    db: DatabaseManager, key: str, token: str, *, payload: str | None, complete: bool,
) -> bool:
    """Publish successful prices and release the lease. Preserve older useful data on failure."""
    if payload is not None and len(payload) > _MAX_PAYLOAD_LENGTH:
        payload = None

    def finish(session: Session) -> bool:
        row = session.get(ReportChartPriceWindow, key, with_for_update=True)
        if row is None or row.lease_token != token:
            return False
        if payload is None:
            if row.payload is None:
                session.delete(row)
            else:
                row.lease_token = None
                row.lease_until = None
                if row.expires_at is not None and row.expires_at <= time():
                    row.expires_at = time() + _FAILED_REFRESH_COOLDOWN_SECONDS
            return False

        now = time()
        row.payload = payload
        row.saved_at = now
        row.expires_at = None if complete else now + _PARTIAL_TTL_SECONDS
        row.lease_token = None
        row.lease_until = None
        return True

    try:
        return _write(db, finish)
    except Exception as exc:
        logger.debug("Chart price cache write unavailable (%s)", type(exc).__name__)
        return False
