"""Read comparable market movements directly from a saved market review."""

from datetime import date, datetime
from math import isfinite
from zoneinfo import ZoneInfo

from src.report_language import normalize_report_language
from src.utils.market_review_region import MARKET_REVIEW_REGION_SET, normalize_market_review_region_lenient

_EASTERN = ZoneInfo("America/New_York")


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _field(record, key, camel_key):
    return record.get(key, record.get(camel_key))


def _label(value):
    return value.strip()[:160] if isinstance(value, str) and value.strip() else None


def _region(value):
    return normalize_market_review_region_lenient(value) if _label(value) else None


def _session(value):
    if not isinstance(value, str):
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return value if value == day.isoformat() and day.weekday() < 5 else None


def _row_session(row):
    stamp = _field(row, "session_date", "sessionDate") or _field(row, "trade_date", "tradeDate")
    return _session(stamp)


def _change(row):
    value = _field(row, "change_pct", "changePct")
    if type(value) not in (int, float):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if isfinite(value) else None


def _move(row, *, name=None, code=None, session=None):
    code = code or _label(row.get("code")) or _label(row.get("symbol"))
    label = name or _label(row.get("name")) or code
    change = _change(row)
    if label is None or change is None or row.get("status") in ("missing", "unavailable"):
        return None
    move = {"name": label, "change_pct": change}
    session = session or _row_session(row)
    if code:
        move["code"] = code
    if session:
        move["session_date"] = session
    return move


def _unique(moves):
    unique = {}
    for move in moves:
        key = (move.get("code", move["name"]).casefold(), move.get("session_date"))
        if (previous := unique.setdefault(key, move)) is not None and previous["change_pct"] != move["change_pct"]:
            unique[key] = None  # A conflicting duplicate cannot describe a single move.
    return [move for move in unique.values() if move is not None]


def _native_sectors(value):
    if isinstance(value, list):
        return value
    ranks = _mapping(value)
    return [*_list(ranks.get("top")), *_list(ranks.get("bottom"))]


def _snapshot_session(snapshot):
    session = _session(_field(snapshot, "as_of_date", "asOfDate"))
    if session is None or _region(snapshot.get("market")) != "us":
        return None
    if (raw := _field(snapshot, "as_of", "asOf")) is not None:
        try:
            stamp = datetime.fromisoformat(raw)
            if stamp.utcoffset() is None or stamp.astimezone(_EASTERN).date().isoformat() != session:
                return None
        except (ValueError, TypeError, OverflowError):
            return None
    return session


def _us_sector_moves(payload, language):
    from src.services.us_sector_snapshot import _SECTORS

    names = {symbol: (sector_id, english, chinese) for sector_id, english, symbol, _, chinese in _SECTORS}
    snapshot = _mapping(_field(payload, "us_sector_snapshot", "usSectorSnapshot"))
    session = _snapshot_session(snapshot)
    if session and snapshot.get("status") != "unavailable":
        moves = []
        for row in map(_mapping, _list(snapshot.get("sectors"))):
            symbol = _label(row.get("symbol"))
            if symbol not in names or row.get("status", "available") != "available":
                continue
            sector_id, english, chinese = names[symbol]
            provided_id = _field(row, "sector_id", "sectorId")
            if provided_id is not None and provided_id != sector_id:
                continue
            explicit_day = _field(row, "as_of_date", "asOfDate") or _field(row, "session_date", "sessionDate")
            if explicit_day is not None and _session(explicit_day) != session:
                continue
            name = (_label(_field(row, "name_zh", "nameZh")) or chinese if language == "zh"
                    else _label(row.get("name")) or english)
            if move := _move(row, name=name, code=symbol, session=session):
                moves.append(move)
        if moves:
            return moves

    # There is usually a full ETF snapshot. The derived, archived review only
    # proves names and returns for the explicitly saved leaders and laggards.
    review = _mapping(_field(payload, "us_sector_review", "usSectorReview"))
    reviewed_session = _row_session(review)
    if reviewed_session is None:
        return []
    moves = []
    for row in map(_mapping, [*_list(review.get("strongest")), *_list(review.get("weakest"))]):
        symbol = _label(row.get("symbol"))
        if symbol not in names or (explicit_day := _row_session(row)) not in (None, reviewed_session):
            continue
        _, english, chinese = names[symbol]
        if move := _move(row, name=chinese if language == "zh" else english, code=symbol, session=reviewed_session):
            moves.append(move)
    return moves


def _summarize(payload, *, region=None, language=None):
    indices = _unique(move for row in map(_mapping, _list(payload.get("indices"))) if (move := _move(row)) is not None)
    sectors = _unique(_us_sector_moves(payload, language)) if region == "us" else []
    if not sectors:
        sectors = _unique(move for row in map(_mapping, _native_sectors(payload.get("sectors")))
                          if (move := _move(row)) is not None)
    result = {"indices": indices, "sectors": sectors}
    if region:
        result["region"] = region
    dates = {move["session_date"] for move in (*indices, *sectors) if "session_date" in move}
    if not dates:
        explicit_dates = [_row_session(payload)]
        if region == "us":
            explicit_dates.extend((
                _snapshot_session(_mapping(_field(payload, "us_sector_snapshot", "usSectorSnapshot"))),
                _row_session(_mapping(_field(payload, "us_sector_review", "usSectorReview"))),
            ))
        dates.update(day for day in explicit_dates if day)
    if len(dates) == 1:
        result["session_date"] = dates.pop()
    return result if indices or sectors or "session_date" in result else None


def summarize_market_review_archive(context_snapshot: dict) -> dict | None:
    """Extract stored numeric observations without interpreting report wall time or prose."""
    context = _mapping(context_snapshot)
    payload = _mapping(_field(context, "market_review_payload", "marketReviewPayload"))
    if not payload or payload.get("kind", "market_review") != "market_review":
        return None
    region = _region(payload.get("region")) or _region(_field(context, "market_review_region", "marketReviewRegion"))
    language = normalize_report_language(payload.get("language") or _field(context, "report_language", "reportLanguage"))
    markets = payload.get("markets")
    editions = markets.items() if isinstance(markets, dict) else ((None, child) for child in _list(markets))
    children = []
    seen = set()
    for key, child in editions:
        child = _mapping(child)
        key_region, child_region = _region(key), _region(child.get("region"))
        if key_region and child_region and key_region != child_region:
            continue
        market = child_region or key_region
        if market not in MARKET_REVIEW_REGION_SET or market in seen:
            continue
        summary = _summarize(child, region=market, language=normalize_report_language(child.get("language") or language))
        children.append(summary or {"region": market, "indices": [], "sectors": []})
        seen.add(market)
    if children:
        result = {"indices": [], "sectors": [], "markets": children}
        if region:
            result["region"] = region
        return result
    return _summarize(payload, region=region, language=language)
