"""Free extended prices are tied to the exact exchange phase and close."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from src.services import watchlist_extended_quotes as quotes

_ET = ZoneInfo("America/New_York")


def at(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=_ET)


@pytest.mark.parametrize(("when", "phase", "reference"), [
    ("2026-12-04T03:59", None, None),
    ("2026-12-04T04:00", "premarket", date(2026, 12, 3)),
    ("2026-12-04T09:30", None, None),
    ("2026-12-04T16:00", "postmarket", date(2026, 12, 4)),
    ("2026-12-04T20:00", None, None),
    ("2026-11-26T08:00", None, None),
    ("2026-11-27T06:00", "premarket", date(2026, 11, 25)),
    ("2026-11-27T13:00", "postmarket", date(2026, 11, 27)),
    ("2026-11-27T16:59", "postmarket", date(2026, 11, 27)),
    ("2026-11-27T17:00", None, None),
    ("2026-12-05T08:00", None, None),
])
def test_official_extended_trade_windows(when, phase, reference):
    window = quotes.extended_session(at(when))
    if phase is None:
        assert window is None
    else:
        assert window.phase == phase and window.reference_session_date == reference
        assert window.starts_at <= at(when) < window.ends_at
        assert window.reference_close_at.date() == reference


def test_dates_and_dst_eligibility(monkeypatch):
    assert quotes.display_session_date(at("2026-11-26T12:00")) == date(2026, 11, 25)
    assert quotes.display_session_date(at("2026-12-05T12:00")) == date(2026, 12, 4)
    assert quotes.display_session_date(at("2026-12-07T01:00")) == date(2026, 12, 7)
    dst_window = quotes.extended_session_for_date(date(2026, 3, 9), "premarket")
    regular = quotes.extended_session_for_date(date(2026, 11, 27), "regular")
    assert dst_window.starts_at.isoformat() == "2026-03-09T04:00:00-04:00"
    assert dst_window.reference_close_at.isoformat() == "2026-03-06T16:00:00-05:00"
    assert regular.ends_at == at("2026-11-27T13:00")
    assert quotes.extended_session(datetime(2026, 12, 4, 16)) is None
    monkeypatch.setattr(quotes.trading_calendar, "_XCALS_AVAILABLE", False)
    assert quotes.display_session_date(at("2026-12-04T17:00")) is None
    assert quotes.extended_session(at("2026-12-04T17:00")) is None


def _mock_network(monkeypatch, handler, *, allow_alpaca=True):
    client = httpx.AsyncClient
    monkeypatch.setattr(quotes, "_credentials", lambda: ("synthetic-key", "synthetic-secret") if allow_alpaca else ("", ""))
    monkeypatch.setattr(quotes.httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(handler), **kw))


def _bar(mark: str, close: float) -> dict:
    return {"t": at(mark).isoformat(), "o": close, "h": close, "l": close, "c": close, "v": 500}


def _trade(mark: str, price: float) -> dict:
    return {"t": at(mark).isoformat(), "p": price}


def test_latest_routes_use_only_free_venues_and_same_phase_as_of(monkeypatch):
    requested = []

    def handler(request):
        if request.url.host == "query1.finance.yahoo.com":
            assert "APCA-API-KEY-ID" not in request.headers
            return httpx.Response(403)
        assert request.url.host == "data.alpaca.markets"
        assert request.headers["APCA-API-KEY-ID"] == "synthetic-key"
        parameters = request.url.params
        requested.append((request.url.path, dict(parameters)))
        if request.url.path.endswith("/trades/latest"):
            if parameters["feed"] == "iex":
                return httpx.Response(200, json={"trades": {
                    "AAPL": _trade("2026-12-04T16:39", 110),
                    "NVDA": _trade("2026-12-04T16:41", 500),
                    "TSLA": _trade("2026-12-04T16:00", 115),
                }})
            return httpx.Response(200, json={"trades": {
                "AAPL": _trade("2026-12-04T16:22", 105),
                "MSFT": _trade("2026-12-04T16:24", 120),
                "NVDA": _trade("2026-12-04T16:26", 250),
                "TSLA": _trade("2026-12-03T16:04", 115),
            }})
        if parameters["timeframe"] == "1Day":
            return httpx.Response(200, json={"bars": {
                "AAPL": [_bar("2026-12-04T00:00", 100)],
                "MSFT": [_bar("2026-12-03T00:00", 70)],
            }})
        return httpx.Response(200, json={"bars": {"NVDA": [_bar("2026-12-04T16:25", 700)]}})

    _mock_network(monkeypatch, handler)
    now = at("2026-12-04T16:40")
    window = quotes.extended_session(now)
    result = quotes.fetch_extended_watchlist_quotes(["AAPL.US", "AAPL", "MSFT", "NVDA", "TSLA", "^GSPC"], session=window, now=now)
    assert set(result) == {"AAPL", "MSFT"}
    apple = result["AAPL"]
    assert (apple.source, apple.price_kind, apple.provider_timestamp, apple.current_price) == (
        "alpaca_iex", "trade", at("2026-12-04T16:39"), 110,
    )
    assert apple.reference_date == apple.session_date == apple.provider_date == date(2026, 12, 4)
    assert (apple.reference_source, apple.reference_price, apple.change_percent) == ("alpaca_sip_delayed", 100, 10)
    microsoft = result["MSFT"]
    assert (microsoft.source, microsoft.current_price) == ("alpaca_sip_delayed", 120)
    assert microsoft.reference_price is microsoft.change_percent is microsoft.reference_date is None
    latest = [parameters for path, parameters in requested if path.endswith("/trades/latest")]
    assert {parameters["feed"] for parameters in latest} == {"iex", "delayed_sip"}
    assert {parameters["symbols"] for parameters in latest} == {"AAPL,MSFT,NVDA,TSLA"}


def test_cold_weekend_rebuilds_exact_premarket_with_prior_close_in_one_full_batch(monkeypatch):
    calls = []
    names = [f"Q{chr(65 + index // 26)}{chr(65 + index % 26)}" for index in range(43)]

    def handler(request):
        assert request.url.host == "data.alpaca.markets" and request.url.path.endswith("/bars")
        params = request.url.params
        calls.append(dict(params))
        assert params["adjustment"] == "raw" and params["feed"] == "sip"
        assert set(params["symbols"].split(",")) == set(names)
        if params["timeframe"] == "1Day":
            assert params["start"] == "2026-12-03T05:00:00+00:00"
            return httpx.Response(200, json={"bars": {
                code: [_bar("2026-12-03T00:00", 100), _bar("2026-12-04T00:00", 900)] for code in names
            }})
        assert params["timeframe"] == "5Min" and params["end"] == "2026-12-04T14:25:00+00:00"
        return httpx.Response(200, json={"bars": {code: [
            _bar("2026-12-03T09:25", 800), _bar("2026-12-04T04:00", 108),
            _bar("2026-12-04T09:25", 110), _bar("2026-12-04T09:30", 120),
        ] for code in names}})

    _mock_network(monkeypatch, handler)
    window = quotes.extended_session_for_date(date(2026, 12, 4), "premarket")
    result = quotes.fetch_extended_watchlist_quotes(names, session=window, now=at("2026-12-05T11:30"))
    assert set(result) == set(names) and len(calls) == 2
    entry = result[names[0]]
    assert (entry.current_price, entry.price_kind, entry.change_percent) == (110, "bar_close", 10)
    assert entry.provider_timestamp == at("2026-12-04T09:25")
    assert entry.observed_through == window.ends_at == at("2026-12-04T09:30")
    assert entry.reference_date == date(2026, 12, 3)


def _yahoo_series(rows, *, symbol="AAPL"):
    return {"chart": {"result": [{
        "meta": {"symbol": symbol, "currency": "USD"},
        "timestamp": [int(at(mark).timestamp()) for mark, _, _ in rows],
        "indicators": {"quote": [{
            "open": [price for _, price, _ in rows], "high": [price for _, price, _ in rows],
            "low": [price for _, price, _ in rows], "close": [price for _, price, _ in rows],
            "volume": [volume for _, _, volume in rows],
        }]},
    }], "error": None}}


def test_yahoo_chart_and_historic_quote_respect_exact_half_day_and_real_ohlcv(monkeypatch):
    def handler(request):
        assert request.url.host == "query1.finance.yahoo.com"
        assert not any(header.startswith("apca-") for header in request.headers)
        if request.url.params["interval"] == "1d":
            return httpx.Response(200, json=_yahoo_series([("2026-11-27T09:30", 100, 1000)]))
        assert request.url.params["includePrePost"] == "true"
        assert int(request.url.params["period1"]) == int(at("2026-11-27T13:00").timestamp())
        return httpx.Response(200, json=_yahoo_series([
            ("2026-11-26T13:55", 800, 5), ("2026-11-27T12:55", 89, 55),
            ("2026-11-27T13:00", 102, 0), ("2026-11-27T13:05", 110, 200),
            ("2026-11-27T16:55", 115, 0), ("2026-11-27T17:00", 120, 55),
        ]))

    _mock_network(monkeypatch, handler, allow_alpaca=False)
    window = quotes.extended_session_for_date(date(2026, 11, 27), "postmarket")
    chart = quotes.fetch_watchlist_session_bars(["AAPL"], session=window, now=at("2026-11-27T13:07"))["AAPL"]
    assert chart.source == "yfinance" and len(chart.bars) == 1
    assert chart.bars[0].volume is None and chart.bars[0].close == 102
    result = quotes.fetch_extended_watchlist_quotes(["AAPL"], session=window, now=at("2026-11-28T11:30"))
    apple = result["AAPL"]
    assert (apple.current_price, apple.reference_price, apple.change_percent) == (115, 100, 15)
    assert apple.observed_through == at("2026-11-27T17:00") and apple.provider_date == date(2026, 11, 27)


def test_yahoo_fallback_rotates_43_symbols_across_three_bounded_slots():
    codes = tuple(str(index) for index in range(43))
    start = at("2026-12-04T04:00")
    slots = [quotes._rotated_yahoo(codes, start + timedelta(minutes=5 * index)) for index in range(3)]
    assert all(len(chunk) == 16 for chunk in slots)
    assert set.union(*map(set, slots)) == set(codes)


def test_full_day_uses_one_provider_call_and_reapplies_phase_volume_and_cutoff(monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.host == "query1.finance.yahoo.com"
        assert request.url.params["includePrePost"] == "true"
        assert request.url.params["interval"] == "5m"
        return httpx.Response(200, json=_yahoo_series([
            ("2026-11-27T04:00", 100, 0), ("2026-11-27T09:30", 101, 600),
            ("2026-11-27T13:00", 102, 0), ("2026-11-27T16:50", 103, 0), ("2026-11-27T16:55", 104, 0),
        ]))

    _mock_network(monkeypatch, handler, allow_alpaca=False)
    day = date(2026, 11, 27)
    sessions = [quotes.extended_session_for_date(day, phase) for phase in ("premarket", "regular", "postmarket")]
    clock = at("2026-11-27T16:57")
    result = quotes.fetch_watchlist_day_bars("AAPL", sessions=sessions, now=clock, provider_order=("yfinance",))
    assert len(requests) == 1
    assert requests[0].url.params["period1"] == str(int(at("2026-11-27T04:00").timestamp()))
    assert requests[0].url.params["period2"] == str(int(clock.timestamp()))
    assert [row.close for row in result["premarket"].bars] == [100]
    assert [row.close for row in result["regular"].bars] == [101]
    assert [row.close for row in result["postmarket"].bars] == [102, 103]
    assert [row.volume for series in result.values() for row in series.bars] == [None, 600, None, None]
