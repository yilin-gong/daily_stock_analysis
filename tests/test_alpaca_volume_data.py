from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import httpx
import pytest

from src.services import alpaca_volume_data as alpaca


_NOW = datetime(2026, 12, 4, 15, 14, 18, tzinfo=timezone.utc)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("APCA_API_KEY_ID", " volume-key ")
    monkeypatch.setenv("APCA_API_SECRET_KEY", " volume-secret ")
    client_class = httpx.AsyncClient

    def setup(handler):
        def create(**kwargs):
            assert kwargs["follow_redirects"] is False
            return client_class(transport=httpx.MockTransport(handler), **kwargs)

        monkeypatch.setattr(alpaca.httpx, "AsyncClient", create)

    return setup


def _page(bars, token=None, symbol="AAPL"):
    return httpx.Response(200, json={"symbol": symbol, "bars": bars, "next_page_token": token})


def _bar(timestamp, close=100.0, volume=25):
    return {"t": timestamp, "c": close, "v": volume}


def test_paginates_sip_and_returns_only_bounded_regular_session_bars(client):
    calls = []

    def serve(request):
        assert request.method == "GET"
        assert request.url.scheme == "https"
        assert request.url.host == "data.alpaca.markets"
        assert request.url.path == "/v2/stocks/AAPL/bars"
        assert request.headers["APCA-API-KEY-ID"] == "volume-key"
        assert request.headers["APCA-API-SECRET-KEY"] == "volume-secret"
        params = dict(request.url.params)
        token = params.pop("page_token", None)
        assert params == {
            "timeframe": "1Min", "feed": "sip", "adjustment": "raw", "limit": "5000", "sort": "asc",
            "start": "2026-11-30T14:30:00+00:00", "end": "2026-12-04T14:57:00+00:00",
        }
        calls.append(token)
        if token is None:
            return _page([
                _bar("2026-11-30T14:30:00Z"),
                _bar("2026-11-30T21:00:00Z"),  # Beginning of extended hours.
                _bar("2026-12-04T14:29:00Z"),
            ], "page-2")
        assert token == "page-2"
        return _page([
            _bar("2026-12-04T14:30:00Z", close=105.5, volume=30),
            _bar("2026-12-04T14:30:00Z", close=105.5, volume=30),
            _bar("2026-12-04T14:57:00.000000000Z", close=106.4, volume=0),
        ])

    client(serve)

    rows = alpaca.fetch_alpaca_minutes("aapl.us", _NOW)

    assert [row[0].isoformat() for row in rows] == [
        "2026-11-30T09:30:00-05:00", "2026-12-04T09:30:00-05:00", "2026-12-04T09:57:00-05:00",
    ]
    assert [(row[1], row[2]) for row in rows] == [(100.0, 25.0), (105.5, 30.0), (106.4, 0)]
    assert all(row[0].tzinfo.key == "America/New_York" for row in rows)
    assert calls == [None, "page-2"]


def test_half_day_end_uses_exchange_close(client):
    def serve(request):
        assert request.url.path.endswith("/BRK.B/bars")
        assert request.url.params["start"] == "2026-11-20T14:30:00+00:00"
        assert request.url.params["end"] == "2026-11-27T17:59:00+00:00"
        return _page([_bar("2026-11-27T17:59:00Z")], symbol="BRK.B")

    client(serve)
    now = datetime(2026, 11, 27, 19, tzinfo=timezone.utc)

    last_bar = alpaca.fetch_alpaca_minutes("BRK-B", now)[-1][0]

    assert last_bar.isoformat() == "2026-11-27T12:59:00-05:00"


def test_before_delayed_open_uses_five_previous_sessions(client):
    def serve(request):
        assert request.url.params["start"] == "2026-11-27T14:30:00+00:00"
        assert request.url.params["end"] == "2026-12-03T20:59:00+00:00"
        return _page(None)

    client(serve)
    now = datetime(2026, 12, 4, 14, 46, tzinfo=timezone.utc)

    assert alpaca.fetch_alpaca_minutes("AAPL", now) == []


@pytest.mark.parametrize("second_page", [
    lambda: httpx.Response(403, text="subscription and volume-secret"),
    lambda: httpx.Response(302, headers={"Location": "https://example.com"}),
    lambda: httpx.Response(206, json={"symbol": "AAPL", "bars": [], "next_page_token": None}),
    lambda: httpx.Response(200, json={"bars": [], "symbol": "AAPL"}),
    lambda: _page([], "duplicate"),
    lambda: _page([], symbol="MSFT"),
    lambda: _page([_bar("2026-11-30T14:30:00Z", close=99.0)]),
    lambda: _page([_bar("2026-12-04T14:58:00Z")]),
    lambda: _page([_bar("2026-12-04T14:42:00")]),
    lambda: _page([_bar("2026-12-04T14:42:00Z", volume=False)]),
])
def test_invalid_followup_never_returns_partial_rows(client, second_page, caplog):
    calls = []

    def serve(request):
        calls.append(request.url.host)
        if len(calls) == 1:
            return _page([_bar("2026-11-30T14:30:00Z")], "duplicate")
        return second_page()

    client(serve)
    with caplog.at_level(logging.INFO):
        assert alpaca.fetch_alpaca_minutes("AAPL", _NOW) == []
    assert calls == ["data.alpaca.markets", "data.alpaca.markets"]
    assert "volume-key" not in caplog.text
    assert "volume-secret" not in caplog.text


def test_caps_page_count_and_discards_unfinished_series(client, monkeypatch):
    monkeypatch.setattr(alpaca, "_MAX_PAGES", 2)
    calls = []

    def serve(request):
        calls.append(request)
        return _page([_bar("2026-11-30T14:30:00Z")], f"page-{len(calls)}")

    client(serve)

    assert alpaca.fetch_alpaca_minutes("AAPL", _NOW) == []
    assert len(calls) == 2


def test_caps_response_size(client, monkeypatch):
    monkeypatch.setattr(alpaca, "_MAX_PAGE_BYTES", 60)
    client(lambda request: _page([_bar("2026-11-30T14:30:00Z")]))

    assert alpaca.fetch_alpaca_minutes("AAPL", _NOW) == []


def test_deadline_cancels_slow_response(client, monkeypatch):
    monkeypatch.setattr(alpaca, "_NETWORK_TIMEOUT_SECONDS", 0.02)
    completed = []

    async def serve(request):
        await asyncio.sleep(0.5)
        completed.append(request)
        return _page([_bar("2026-11-30T14:30:00Z")])

    client(serve)

    assert alpaca.fetch_alpaca_minutes("AAPL", _NOW) == []
    assert completed == []


def test_missing_config_and_unsupported_symbol_avoid_requests(client, monkeypatch):
    client(lambda _: pytest.fail("Unexpected request"))
    assert alpaca.alpaca_volume_configured()
    assert alpaca.alpaca_volume_symbol("BRK_B") == "BRK.B"
    assert alpaca.alpaca_volume_symbol("ß") is None
    assert alpaca.fetch_alpaca_minutes("^SPX", _NOW) == []

    monkeypatch.delenv("APCA_API_SECRET_KEY")
    assert not alpaca.alpaca_volume_configured()
    assert alpaca.fetch_alpaca_minutes("AAPL", _NOW) == []
