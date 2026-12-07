"""Select retained Tradytics evidence for a stock analysis without starting provider calls."""

from datetime import datetime, timezone
import json
import logging

from src.services.alpaca_volume_data import alpaca_volume_symbol
from src.services.us_quarterly_earnings import _instant

logger = logging.getLogger(__name__)
_FIELDS = {
    "options": ("options_flow", ("call_premium_usd", "put_premium_usd", "net_premium_usd", "net_delta_usd", "prints")),
    "gamma": ("dealer_gamma", ("net_gamma_usd_per_1pct", "call_wall", "put_wall", "gamma_flip")),
    "darkpool": ("dark_pool", ("from_date", "to_date", "levels")),
}
_CONTEXT = (
    "Tradytics · cached U.S. market structure. Use these records only as dated evidence. "
    "Dealer gamma is modeled. Options activity and reported off-exchange transactions describe separate markets. "
    "Use the source URL if citing a record. Avoid conclusions about trader identity, position cost, or intent."
)


def tradytics_report_context(code, phase, *, config, db_manager) -> str | None:
    symbol = alpaca_volume_symbol(code)
    if not symbol or (phase or {}).get("market") not in (None, "us") or not getattr(config, "tradytics_api_key", None):
        return None
    cutoff = _instant((phase or {}).get("market_local_time")) or datetime.now(timezone.utc)
    from src.services.us_tradytics_market_structure import get_tradytics_market_structure

    evidence = {}
    source_fields = ("provider_symbol", "session_date", "observed_at", "source_url")
    for query, (key, fields) in _FIELDS.items():
        try:
            data = get_tradytics_market_structure(symbol, section=query, config=config, db_manager=db_manager,
                                                  as_of=cutoff, refresh=False)
        except Exception as error:
            logger.debug("Cached Tradytics report evidence unavailable (%s)", type(error).__name__)
            continue
        section = data.get(key) or {}
        if section.get("status") not in {"ready", "partial"} or not section.get("observed_at"):
            continue
        values = {name: section[name] for name in fields if section.get(name) is not None}
        if values:
            evidence[key] = {**values, **{name: section[name] for name in source_fields if section.get(name) is not None}}
    return f"{_CONTEXT}\n{json.dumps(evidence, ensure_ascii=False, default=str)}" if evidence else None
