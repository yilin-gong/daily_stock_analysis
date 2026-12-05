"""Validate and render the observed U.S. price-band volume estimate without I/O."""

from collections.abc import Mapping
from datetime import datetime
from math import fsum, isclose, isfinite

_PROVIDERS = {"alpaca_sip": "Alpaca SIP", "akshare_eastmoney": "AKShare / Eastmoney"}


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value)
        return result if result.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if isfinite(number) else None


def _stock_code(value: object) -> str:
    return value.strip().upper().removesuffix(".US").replace("-", ".").replace("_", ".") if isinstance(value, str) else ""


def is_valid_us_volume_profile(
    profile: object, stock_code: str | None = None, *, as_of: datetime | None = None,
) -> bool:
    """Identify a supported, internally consistent estimate with observed bins."""
    if not isinstance(profile, Mapping) or profile.get("status") != "available":
        return False
    code = _stock_code(profile.get("stock_code"))
    source = profile.get("source")
    if not code or (stock_code is not None and code != _stock_code(stock_code)):
        return False
    if (
        not isinstance(source, str)
        or source not in _PROVIDERS
        or profile.get("method") != "minute_close"
        or profile.get("bar_interval_minutes") != 1
        or profile.get("session_timezone") != "America/New_York"
    ):
        return False
    start, end = _timestamp(profile.get("window_start")), _timestamp(profile.get("window_end"))
    if start is None or end is None or start > end:
        return False
    if as_of is not None and (as_of.utcoffset() is None or end > as_of):
        return False
    bars, sessions = profile.get("bar_count"), profile.get("session_count")
    if any(type(value) is not int or value < 1 for value in (bars, sessions)) or sessions > bars:
        return False
    total = _number(profile.get("total_volume"))
    bins = profile.get("bins")
    if total is None or total <= 0 or not isinstance(bins, list) or not 1 <= len(bins) <= 16:
        return False

    observed = []
    previous_high = 0.0
    for row in bins:
        if not isinstance(row, Mapping):
            return False
        low, high, volume, percent = (_number(row.get(key)) for key in ("price_low", "price_high", "volume", "volume_percent"))
        if low is None or high is None or volume is None or percent is None:
            return False
        if not (0 < low <= high and previous_high <= low and 0 < volume <= total and 0 < percent <= 100):
            return False
        if not isclose(percent, volume / total * 100, rel_tol=1e-6, abs_tol=0.001):
            return False
        previous_high = high
        observed.append(volume / total)
    return isclose(fsum(observed), 1.0, abs_tol=1e-6)


def format_us_volume_profile_evidence(profile: object, *, stock_code: str, report_language: str) -> str:
    """Provide compact model input with a distinct method and interpretation."""
    if not is_valid_us_volume_profile(profile, stock_code):
        return ""
    provider = _PROVIDERS[profile["source"]]
    bins = "\n".join(
        f"- USD {row['price_low']:.2f}–{row['price_high']:.2f}: {row['volume_percent']:.2f}%"
        for row in profile["bins"]
    )
    if report_language in {"en", "ko"}:
        coverage = "Includes a partial U.S. session." if profile.get("includes_current_partial_session") else ""
        return (
            "\n## Estimated U.S. trading volume by price band\n"
            f"Source {provider}. Sample {profile['window_start']} through {profile['window_end']} (New York), "
            f"{profile['bar_count']} regular-session minute bars over {profile['session_count']} sessions. {coverage}\n"
            "Volume for each minute is assigned to its closing-price band. These percentages describe the sample's "
            "traded volume. They cannot establish current holders' cost, profitable share ratio or chip concentration. "
            "Discuss them only as an estimated trading-volume distribution. Do not fill native chip fields from this estimate.\n"
            f"{bins}\n"
        )
    coverage = "包含尚未完整收录的美股交易时段。" if profile.get("includes_current_partial_session") else ""
    return (
        "\n## 美股按价位成交量分布（估算）\n"
        f"来源 {provider}。样本 {profile['window_start']} 至 {profile['window_end']}（纽约时间），"
        f"覆盖 {profile['session_count']} 个常规交易日、{profile['bar_count']} 根分钟线。{coverage}\n"
        "每分钟成交量归入该分钟收盘价所在的区间。以下比例表示样本成交量分布，"
        "无法推断当前持仓人的平均成本、获利比例或筹码集中度。只可注明为成交量价带估算，不能用来填充原生筹码字段。\n"
        f"{bins}\n"
    )
