from __future__ import annotations

import pytest

from src.services.stock_move_explanation import build_stock_move_explanation


def _phase(*, market="us", stamp="2026-12-04T17:30:00-05:00", session="2026-12-04",
           effective="2026-12-04", phase="postmarket"):
    return {
        "market": market, "market_local_time": stamp, "session_date": session,
        "effective_daily_bar_date": effective, "phase": phase,
    }


def _chart(phase, *, code="NVDA", previous="2026-12-03", source="YfinanceFetcher",
           basis="provider_adjusted", price=105):
    return {
        "version": 1, "stock_code": code, "market": phase["market"], "source": source, "price_basis": basis,
        "report_at": phase["market_local_time"], "as_of_session": phase["effective_daily_bar_date"],
        "bars": [[previous, 100, 101, 99, 100, 100_500],
                 [phase["effective_daily_bar_date"], 100, 106, 98, price, 120_300]],
    }


def _quote(**changes):
    return {
        "code": "NVDA", "market": "us", "source": "finnhub",
        "price": 105, "pre_close": 100, "change_pct": 5, "currency": "USD",
        "provider_timestamp": "2026-12-04T11:56:00-05:00", "quote_date": "2026-12-04", **changes,
    }


def _article(title, *, url="https://publisher.example/stocks/nvidia", date="2026-12-04T11:40:00-05:00", **changes):
    return {
        "title": title, "url": url, "published_at": date, "publisher": "Publisher",
        "source_channel": "Codex Web", "verification": "source_metadata", **changes,
    }


def _run(phase=None, context=None, news=(), *, stock_code="NVDA", stock_name="NVIDIA Corporation"):
    return build_stock_move_explanation(
        stock_code=stock_code, stock_name=stock_name, market_phase_summary=phase or _phase(),
        context=context or {}, news_items=news,
    )


def test_intraday_uses_one_same_provider_pair_and_relative_close_session():
    phase = _phase(stamp="2026-12-04T12:00:00-05:00", effective="2026-12-03", phase="intraday")
    move = _run(phase, {"realtime_quote_raw": _quote()})
    assert (move["status"], move["direction"], move["change_pct"]) == ("available", "up", 5)
    assert (move["price"], move["previous_close"], move["basis"], move["source"], move["currency"]) == (
        105, 100, "session_quote", "finnhub", "USD",
    )
    assert (move["session_date"], move["previous_session_date"], move["observed_at"]) == (
        "2026-12-04", "2026-12-03", "2026-12-04T11:56:00-05:00",
    )


@pytest.mark.parametrize("bad_quote", [
    {"is_stale": True}, {"provider_timestamp": None, "fetched_at": "2026-12-04T11:59:00-05:00"},
    {"provider_timestamp": "2026-12-04T11:11:00-05:00"},
    {"provider_timestamp": "2026-12-04T12:15:00-05:00"}, {"quote_date": "2026-12-03"},
    {"code": "MSFT"}, {"market": "cn"}, {"change_pct": -3},
    {"pre_close": None}, {"price": float("inf")}, {"source": "fallback"},
])
def test_incoherent_quote_never_uses_its_percent_or_pairs_with_daily_prices(bad_quote):
    phase = _phase(stamp="2026-12-04T12:00:00-05:00", effective="2026-12-03", phase="intraday")
    move = _run(phase, {"realtime_quote_raw": _quote(**bad_quote)})
    assert move["status"] == "unavailable"
    assert move["reason"] == "missing_comparable_prices"
    assert move["change_pct"] is None and move["catalysts"] == []


def test_after_close_uses_frozen_bars_and_the_publication_cutoff_is_the_close():
    phase = _phase()
    move = _run(phase, {"technical_chart_snapshot": _chart(phase, price=98), "realtime_quote_raw": _quote()},
                news=[
        _article("NVIDIA announces a new customer contract", date="2026-12-03T17:25:00-05:00"),
        _article("NVIDIA reports new guidance after the close", url="https://publisher.example/late", date="2026-12-04T16:45:00-05:00"),
        _article("NVIDIA changes guidance", url="https://publisher.example/late-edit", updated_at="2026-12-04T17:45:00-05:00"),
    ])
    assert (move["basis"], move["price_basis"], move["direction"], move["change_pct"]) == (
        "completed_daily_close", "provider_adjusted", "down", -2,
    )
    assert move["observed_at"] == "2026-12-04T16:00:00-05:00"
    assert len(move["catalysts"]) == 1
    assert move["catalysts"][0]["relationship"] == "issuer_event"
    assert move["explanation"]["kind"] == "issuer_event"


def test_news_dedup_and_attribution_need_same_issuer_direction_timing_and_verified_metadata():
    phase = _phase(stamp="2026-12-04T12:00:00-05:00", effective="2026-12-03", phase="intraday")
    strongest = _article("NVIDIA shares rose due to a revised earnings outlook", url="https://publisher.example/known")
    items = [
        strongest,
        _article(strongest["title"], url=strongest["url"] + "?utm_medium=test"),
        _article("Chip stocks rally as the sector gains", url="https://publisher.example/sector"),
        _article("NVIDIA adds guidance", verification="link_only", url="https://publisher.example/opened"),
        _article("NVIDIA reports earnings", verification="search_discovery", url="https://publisher.example/search"),
        _article("NVIDIA reports earnings", url="https://publisher.example/date-only", date="2026-12-04"),
        _article("NVIDIA shares rose due to industry demand", url="https://publisher.example/future", date="2026-12-04T13:00:00-05:00"),
        _article("NVIDIA shares fell due to a weak outlook", url="https://publisher.example/wrong-direction"),
        _article("NVIDIA shares rose after earnings", url="https://publisher.example/after"),
        _article("NVIDIA and rival shares rose due to a revised outlook", url="https://publisher.example/mixed-subject"),
        _article("NVIDIA reports earnings", url="http://127.0.0.1/local"),
    ]
    move = _run(phase, {"realtime_quote_raw": _quote(), "report_language": "en"}, items)
    [explicit] = [row for row in move["catalysts"] if row["relationship"] == "reported_explanation"]
    assert explicit["url"] == strongest["url"]
    assert explicit["reported_factor"] == "a revised earnings outlook"
    assert move["explanation"]["kind"] == "publisher_attribution"
    assert move["explanation"]["source_url"] == strongest["url"]
    assert "Publisher attributed" in move["explanation"]["text"]
    assert all(row["url"] not in {item["url"] for item in items[1:7]} for row in move["catalysts"])


def test_a_comparator_needs_the_same_sessions_basis_and_market():
    phase = _phase()
    base = {
        "kind": "benchmark", "symbol": "SPY", "name": "SPY", "market": "us", "session_date": "2026-12-04",
        "previous_session_date": "2026-12-03", "change_pct": 2, "source": "Yahoo Finance",
        "basis": "completed_daily_close", "price_basis": "split_dividend_adjusted",
    }
    move = _run(phase, {"technical_chart_snapshot": _chart(phase), "comparisons": [
        {**base, "kind": "sector", "name": "different market", "market": "hk"},
        {**base, "kind": "sector", "name": "different date", "session_date": "2026-12-03"},
        {**base, "kind": "sector", "name": "different basis", "price_basis": "unadjusted"},
        {**base, "kind": "sector", "name": "future quote", "observed_at": "2026-12-04T17:00:00-05:00"},
        base,
    ]})
    [benchmark] = move["comparisons"]
    assert benchmark["relative_change_pct"] == 3
    assert benchmark["relationship"] == "same_direction"
    assert benchmark["symbol"] == "SPY"
    assert move["explanation"]["kind"] == "co_movement"


def test_date_before_holiday_uses_previous_actual_exchange_session():
    phase = _phase(stamp="2026-11-27T14:00:00-05:00", session="2026-11-27", effective="2026-11-27")
    valid = _run(phase, {"technical_chart_snapshot": _chart(phase, previous="2026-11-25")})
    invalid = _run(phase, {"technical_chart_snapshot": _chart(phase, previous="2026-11-26")})
    assert valid["previous_session_date"] == "2026-11-25"
    assert valid["observed_at"] == "2026-11-27T13:00:00-05:00"
    assert invalid["status"] == "unavailable"


def test_historical_daily_fallback_rejects_missing_basis_and_partial_bars():
    phase = _phase()
    same_batch = {
        "data_source": "YfinanceFetcher", "code": "NVDA", "updated_at": "2026-12-04T16:12:00-05:00",
    }
    context = {
        "today": {**same_batch, "date": "2026-12-04", "close": 110},
        "yesterday": {**same_batch, "date": "2026-12-03", "close": 100},
    }
    assert _run(phase, context)["status"] == "unavailable"
    for row in context.values():
        row["price_basis"] = "provider_adjusted"
    assert _run(phase, context)["status"] == "available"
    context["today"]["is_estimated"] = True
    assert _run(phase, context)["status"] == "unavailable"


def test_frozen_snapshot_must_match_saved_report_issuer_and_timestamp():
    phase = _phase()
    for changes in [{"stock_code": "MSFT"}, {"report_at": "2026-12-04T18:00:00-05:00"}, {"price_basis": "unknown"}]:
        invalid = {**_chart(phase), **changes}
        move = _run(phase, {"technical_chart_snapshot": invalid})
        assert move["status"] == "unavailable"
        assert move["explanation"]["kind"] == "unknown"
        assert move["price"] is None


def test_same_clock_logic_can_use_a_verified_other_market_snapshot():
    phase = _phase(market="hk", stamp="2026-12-04T17:30:00+08:00")
    move = _run(phase, {"technical_chart_snapshot": _chart(phase, code="00700.HK", source="verified_hk", basis="unadjusted")},
                stock_code="00700.HK", stock_name="Tencent Holdings")
    assert (move["status"], move["market"], move["observed_at"]) == (
        "available", "hk", "2026-12-04T16:00:00+08:00",
    )
    assert move["comparisons"] == []


def test_present_tense_and_explicit_causal_headlines_attribute_moves_without_accepting_amid():
    phase = _phase(stamp="2026-12-04T12:00:00-05:00", effective="2026-12-03", phase="intraday")
    up_move = _run(phase, {"realtime_quote_raw": _quote(), "report_language": "en"}, [
        _article("NVIDIA shares climb on strong chip demand", url="https://publisher.example/climb"),
    ])
    assert up_move["explanation"]["kind"] == "publisher_attribution"
    assert up_move["catalysts"][0]["reported_factor"] == "strong chip demand"

    down_move = _run(phase, {"realtime_quote_raw": _quote(price=95, change_pct=-5), "report_language": "en"}, [
        _article("NVIDIA stock slides, weighed down by export curbs", url="https://publisher.example/slide"),
    ])
    assert down_move["explanation"]["kind"] == "publisher_attribution"
    assert down_move["catalysts"][0]["reported_factor"] == "export curbs"

    non_causal = _run(phase, {"realtime_quote_raw": _quote(price=95, change_pct=-5), "report_language": "en"}, [
        _article("NVIDIA stock falls amid broader policy debate", url="https://publisher.example/amid"),
    ])
    assert non_causal["explanation"]["kind"] != "publisher_attribution"

