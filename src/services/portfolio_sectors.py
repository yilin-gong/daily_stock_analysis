"""Sector profiles for US positions with bounded, shared lookups."""

from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from threading import Lock
import time
from typing import Literal

from data_provider.us_index_mapping import is_us_stock_code


@dataclass(frozen=True)
class UsSector:
    status: Literal["available", "unsupported", "missing", "failed", "pending"]
    name: str | None = None


_MAX_PENDING = 60
_MAX_CACHE_ENTRIES = 1024
_REQUEST_WAIT_SECONDS = 3
_LOOKUP_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="portfolio-sector")
_LOCK = Lock()
_PENDING: dict[str, Future[UsSector]] = {}
_CACHE: dict[str, tuple[float, UsSector]] = {}
_PENDING_RESULT = UsSector("pending")


def _symbol_key(symbol: str) -> str:
    return symbol.strip().upper().removesuffix(".US").replace("-", ".")


def _lookup_sector(symbol: str) -> UsSector:
    try:
        import yfinance as yf

        info = yf.Ticker(symbol.replace(".", "-")).get_info()
    except Exception:
        return UsSector("failed")
    if not isinstance(info, dict):
        return UsSector("missing")

    returned_symbol = info.get("symbol")
    if isinstance(returned_symbol, str) and returned_symbol and _symbol_key(returned_symbol) != symbol:
        return UsSector("missing")
    asset_type = info.get("quoteType")
    if isinstance(asset_type, str) and asset_type.upper() in {"ETF", "MUTUALFUND", "INDEX"}:
        return UsSector("unsupported")
    raw_sector = info.get("sector") or info.get("sectorDisp")
    if not isinstance(raw_sector, str):
        return UsSector("missing")
    sector = raw_sector.strip()
    if not sector or len(sector) > 64 or sector.casefold() in {"-", "n/a", "none", "unknown", "unclassified"}:
        return UsSector("missing")
    return UsSector("available", sector)


def get_us_portfolio_sectors(symbols: list[str], *, wait_seconds: float = _REQUEST_WAIT_SECONDS) -> dict[str, UsSector]:
    """Share profile results across requests and let slower lookups finish in the background."""
    keys = {symbol: _symbol_key(symbol) for symbol in symbols}
    by_symbol: dict[str, UsSector] = {}
    futures: dict[str, Future[UsSector]] = {}
    now = time.monotonic()
    with _LOCK:
        for symbol, future in list(_PENDING.items()):
            if not future.done():
                continue
            result = future.result()
            ttl = 86400 if result.status in {"available", "unsupported"} else 600
            _CACHE[symbol] = (now + ttl, result)
            del _PENDING[symbol]
        for symbol, (expires, _) in list(_CACHE.items()):
            if expires <= now:
                del _CACHE[symbol]
        while len(_CACHE) > _MAX_CACHE_ENTRIES:
            _CACHE.pop(next(iter(_CACHE)))

        for symbol in dict.fromkeys(keys.values()):
            if not is_us_stock_code(symbol):
                by_symbol[symbol] = UsSector("unsupported")
            elif symbol in _CACHE:
                by_symbol[symbol] = _CACHE[symbol][1]
            else:
                if symbol not in _PENDING and len(_PENDING) < _MAX_PENDING:
                    _PENDING[symbol] = _LOOKUP_EXECUTOR.submit(_lookup_sector, symbol)
                if symbol in _PENDING:
                    futures[symbol] = _PENDING[symbol]

    if futures:
        completed, _ = wait(futures.values(), timeout=wait_seconds)
        by_symbol.update({symbol: future.result() for symbol, future in futures.items() if future in completed})
    return {symbol: by_symbol.get(key, _PENDING_RESULT) for symbol, key in keys.items()}
