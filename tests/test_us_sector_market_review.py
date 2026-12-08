"""U.S. review text and archived structured data use one dated sector snapshot."""

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from src import market_analyzer
from src.core import market_review
from src.core.market_profile import get_profile
from src.core.market_review import _render_market_review_payload_markdown
from src.core.market_strategy import get_market_strategy_blueprint
from src.market_analyzer import MarketAnalyzer, MarketOverview
from src.search_service import SearchResult
from src.services import us_sector_news, us_sector_snapshot


def _analyzer(region, language):
    analyzer = MarketAnalyzer.__new__(MarketAnalyzer)
    analyzer.config = SimpleNamespace(report_language=language, market_review_color_scheme="green_up")
    analyzer.search_service = None
    analyzer.analyzer = None
    analyzer.profile = get_profile(region)
    analyzer.strategy = get_market_strategy_blueprint(region)
    analyzer.region = region
    return analyzer


@pytest.mark.parametrize("language", ["zh", "en"])
def test_new_us_review_uses_one_dated_sector_snapshot_for_prompt_report_and_archive(monkeypatch, language):
    analyzer = _analyzer("us", language)
    source = "https://finance.yahoo.com/quote/XLE/history/"
    price = {
        "market": "us", "as_of_date": "2026-12-04", "previous_session_date": "2026-12-03",
        "status": "partial", "provider": "yfinance", "missing_symbols": ["XLK"],
        "sectors": [{"sector_id": "energy", "name": "Energy", "symbol": "XLE", "status": "available",
                     "as_of_date": "2026-12-04", "change_pct": 1.25, "provider": "yfinance",
                     "price_source_url": source}],
    }
    get_prices = Mock(return_value=price)
    monkeypatch.setattr(market_analyzer, "get_us_sector_snapshot", get_prices)
    schedule = Mock()
    monkeypatch.setattr(market_analyzer, "schedule_us_sector_news_refresh", schedule)
    get_news = Mock(return_value=price)
    monkeypatch.setattr(market_analyzer, "add_us_sector_news", get_news)
    monkeypatch.setattr(analyzer, "_get_main_indices", lambda: [])
    news = SearchResult("Energy story", "", "https://www.reuters.com/business/energy/example/",
                        "Reuters", published_date="2026-12-04", publisher_published_at="2026-12-04T14:00:00-05:00")
    monkeypatch.setattr(analyzer, "search_market_news", lambda: [news])
    monkeypatch.setattr(analyzer, "_merge_persisted_market_intelligence", lambda items: items)
    monkeypatch.setattr(analyzer, "generate_market_review", lambda overview, articles: "## Market review\n\n### Overview\n\nSummary.")
    result = analyzer.run_daily_review_with_snapshot()
    get_prices.assert_called_once()
    assert get_prices.call_args.args[0].tzinfo == ZoneInfo("America/New_York")
    assert len(schedule.call_args.args[0]["sectors"]) == 11
    tagged_news = get_news.call_args.kwargs["report_news"][0]
    assert tagged_news["source_metadata_verified"] is True
    assert tagged_news["published_date"] == "2026-12-04T14:00:00-05:00"
    assert "+1.25%" in analyzer._build_review_prompt(result.overview, [news])
    archived = result.structured_payload["us_sector_snapshot"]
    assert archived["as_of_date"] == price["as_of_date"]
    assert archived["coverage"] == {
        "total_sectors": 11, "priced_sectors": 1, "sectors_with_news": 0, "sectors_with_reported_explanations": 0,
    }
    assert len(archived["sectors"]) == 11 and len(archived["missing_symbols"]) == 10
    for body in (result.report, _render_market_review_payload_markdown(result.structured_payload)):
        assert body.count("XLE") >= 1
        assert body.count("+1.25%") == 1
        assert source in body
        assert "2026-12-03" in body and "2026-12-04" in body


def test_scheduled_us_review_records_every_sector_when_narrative_fails(monkeypatch):
    analyzer = _analyzer("us", "zh")
    wall = datetime(2026, 12, 4, 19, 20, tzinfo=ZoneInfo("America/New_York"))
    monkeypatch.setattr(market_analyzer, "get_market_now", lambda _: wall)
    price = {
        "market": "us", "as_of_date": "2026-12-04", "previous_session_date": "2026-12-03",
        "status": "partial", "provider": "yfinance",
        "sectors": [{"sector_id": "information_technology", "name": "Information Technology", "symbol": "XLK",
                     "as_of_date": "2026-12-04", "status": "available", "change_pct": -1.8, "provider": "yfinance"}],
    }
    monkeypatch.setattr(market_analyzer, "get_us_sector_snapshot", Mock(return_value=price))
    monkeypatch.setattr(market_analyzer, "schedule_us_sector_news_refresh", Mock())
    monkeypatch.setattr(analyzer, "_get_main_indices", lambda: [])
    monkeypatch.setattr(analyzer, "search_market_news", lambda: [])
    monkeypatch.setattr(analyzer, "_merge_persisted_market_intelligence", lambda items: items)
    monkeypatch.setattr(analyzer, "generate_market_review", Mock(side_effect=TimeoutError("synthetic narrative unavailable")))
    ready = False

    def finish_news(snapshot, seconds):
        nonlocal ready
        assert snapshot["as_of_date"] == "2026-12-04"
        assert 0 < seconds <= 40
        ready = True

    def news(snapshot, **_kwargs):
        rows = [dict(row) for row in snapshot["sectors"]]
        technology = next(row for row in rows if row["symbol"] == "XLK")
        technology.update(news_status="pending")
        if ready:
            technology.update(news_status="linked_context", news_evidence=[{
                "url": "https://www.reuters.com/markets/synthetic-close-recap/", "publisher": "Reuters",
                "title": "Tech stocks fall due to weaker chip outlook", "relationship": "reported_explanation",
                "published_at": "2026-12-04T16:01:00-05:00", "summary": "Publisher attributes the decline to weaker chip guidance.",
            }])
        return {**snapshot, "sectors": rows}

    monkeypatch.setattr(market_analyzer, "wait_for_us_sector_news", finish_news)
    monkeypatch.setattr(market_analyzer, "add_us_sector_news", news)
    persist = Mock()
    monkeypatch.setattr(market_review, "MarketAnalyzer", lambda **_: analyzer)
    monkeypatch.setattr(market_review, "_persist_market_review_history", persist)
    result = market_review.run_market_review(
        Mock(), config=analyzer.config, override_region="us", trigger_source="schedule",
        send_notification=False, save_report_file=False, return_structured=True,
    )
    archived = result.market_review_payload["us_sector_snapshot"]
    assert result.market_review_payload["date"] == "2026-12-04"  # Already December 5 in UTC.
    assert ready and len(archived["sectors"]) == 11
    assert persist.call_args.kwargs["market_review_payload"]["us_sector_snapshot"] == archived
    assert archived["coverage"]["sectors_with_reported_explanations"] == 1
    assert "本次模型正文暂不可用" in result.report
    assert "行情覆盖 1/11" in result.report
    assert "Tech stocks fall due to weaker chip outlook" in result.report
    assert len([line for line in result.report.splitlines() if "ssga.com/us/en/intermediary/etfs" in line]) == 11


def test_us_price_failure_keeps_eleven_blanks_without_waiting_for_news(monkeypatch):
    analyzer = _analyzer("us", "zh")
    monkeypatch.setattr(market_analyzer, "get_market_now", lambda _: datetime(2026, 12, 4, 20, tzinfo=ZoneInfo("America/New_York")))
    monkeypatch.setattr(market_analyzer, "get_us_sector_snapshot", Mock(side_effect=OSError("synthetic provider issue")))
    monkeypatch.setattr(market_analyzer, "schedule_us_sector_news_refresh", Mock())
    wait = Mock()
    monkeypatch.setattr(market_analyzer, "wait_for_us_sector_news", wait)
    monkeypatch.setattr(analyzer, "_get_main_indices", lambda: [])
    monkeypatch.setattr(analyzer, "search_market_news", lambda: [])
    monkeypatch.setattr(analyzer, "_merge_persisted_market_intelligence", lambda items: items)
    result = analyzer.run_daily_review_with_snapshot(scheduled=True)
    sectors = result.structured_payload["us_sector_snapshot"]
    assert sectors["coverage"]["priced_sectors"] == 0
    assert len(sectors["sectors"]) == len(sectors["missing_symbols"]) == 11
    assert all(row["change_pct"] is None for row in sectors["sectors"])
    assert "行情覆盖 0/11" in result.report
    wait.assert_not_called()


def test_archived_review_without_sector_snapshot_keeps_original_content(monkeypatch):
    analyzer = _analyzer("us", "zh")
    monkeypatch.setattr(market_analyzer, "get_us_sector_snapshot", Mock(side_effect=AssertionError("unexpected live price")))
    overview = MarketOverview(date="2026-05-15")
    payload = analyzer.build_market_review_payload(overview, [], "## 复盘\n\n### 指数\n\n原始记录。")
    assert "us_sector_snapshot" not in payload
    assert "原始记录" in _render_market_review_payload_markdown(payload)


def test_cn_market_keeps_native_industry_and_theme_rankings(monkeypatch):
    analyzer = _analyzer("cn", "zh")
    get_prices = Mock()
    monkeypatch.setattr(market_analyzer, "get_us_sector_snapshot", get_prices)
    monkeypatch.setattr(analyzer, "_get_main_indices", lambda: [])
    monkeypatch.setattr(analyzer, "_get_market_statistics", lambda _: None)
    sector, concepts = Mock(), Mock()
    monkeypatch.setattr(analyzer, "_get_sector_rankings", sector)
    monkeypatch.setattr(analyzer, "_get_concept_rankings", concepts)
    overview = analyzer.get_market_overview()
    sector.assert_called_once_with(overview)
    concepts.assert_called_once_with(overview)
    get_prices.assert_not_called()


@pytest.mark.parametrize(
    ("wall_iso", "day_iso", "prior_iso", "accepted_at", "future_at", "wrong_day"),
    [
        ("2026-11-30T08:30:00-05:00", "2026-11-27", "2026-11-25", "2026-11-27T14:00:00-05:00",
         "2026-11-27T17:01:00-05:00", "2026-11-30T08:00:00-05:00"),
        ("2026-12-04T16:16:00-05:00", "2026-12-04", "2026-12-03", "2026-12-04T16:15:00-05:00",
         "2026-12-04T16:17:00-05:00", "2026-12-07T08:00:00-05:00"),
    ],
)
def test_dated_us_close_archive_excludes_later_prices_and_evidence(
    monkeypatch, tmp_path, wall_iso, day_iso, prior_iso, accepted_at, future_at, wrong_day,
):
    analyzer = _analyzer("us", "zh")
    wall = datetime.fromisoformat(wall_iso)
    target, prior = date.fromisoformat(day_iso), date.fromisoformat(prior_iso)
    path = tmp_path / "sectors.json"
    monkeypatch.setattr(us_sector_snapshot, "_cache_path", lambda: path)
    fetch = Mock(side_effect=lambda window: {
        symbol: {window.previous: 100.0, window.latest: 101.0} for symbol in us_sector_snapshot._SYMBOLS
    })
    monkeypatch.setattr(us_sector_snapshot, "_fetch_alpaca", fetch)
    monkeypatch.setattr(us_sector_snapshot, "_fetch_yahoo", Mock())
    monkeypatch.setattr(market_analyzer, "schedule_us_sector_news_refresh", Mock())
    monkeypatch.setattr(market_analyzer, "wait_for_us_sector_news", Mock())
    monkeypatch.setattr(market_analyzer, "add_us_sector_news", lambda snapshot, **_: snapshot)
    fail_live = Mock(side_effect=AssertionError("Dated review must not use live quotes"))
    monkeypatch.setattr(analyzer, "_get_main_indices", fail_live)
    yahoo_indices = Mock(return_value={
        "^GSPC": {prior: 100.0, target: 102.0, date(2026, 12, 7): 999.0},
        "^IXIC": {prior: 100.0, date(2026, 12, 7): 999.0},
    })
    monkeypatch.setattr(market_analyzer, "_fetch_yahoo", yahoo_indices)
    news = Mock(return_value=[
        SearchResult("Closing source", "", "https://www.reuters.com/markets/closing-source/",
                     "Reuters", published_date=day_iso, publisher_published_at=accepted_at),
        SearchResult("Too late", "", "https://www.reuters.com/markets/late/", "Reuters", publisher_published_at=future_at),
        SearchResult("Next session", "", "https://www.reuters.com/markets/next/", "Reuters", publisher_published_at=wrong_day),
        SearchResult("Unverified timestamp", "", "https://www.reuters.com/markets/unverified/", "Reuters",
                     published_date=accepted_at),
    ])
    monkeypatch.setattr(analyzer, "search_market_news", news)
    monkeypatch.setattr(analyzer, "_merge_persisted_market_intelligence", Mock(return_value=[
        {"title": "Updated later", "url": "https://www.reuters.com/markets/later-update/",
         "published_date": accepted_at, "updated_at": wrong_day},
        {"title": "Date only", "url": "https://www.reuters.com/markets/date-only/", "published_date": day_iso},
    ]))
    generate = Mock(return_value="## Wrong day generated title\n\n### Summary\n\nClosing observations.")
    monkeypatch.setattr(analyzer, "generate_market_review", generate)
    monkeypatch.setattr(market_review, "MarketAnalyzer", lambda **_: analyzer)
    persist = Mock(return_value=7)
    monkeypatch.setattr(market_review, "_persist_market_review_history", persist)
    notifier = Mock()

    result = market_review.run_market_review(
        notifier, config=analyzer.config, override_region="us", trigger_source="schedule", query_id="close-stable-id",
        expected_us_session=target, review_time=wall, send_notification=False, return_structured=True,
    )

    fail_live.assert_not_called()
    news.assert_called_once_with(max_results=3, session_date=target)
    assert [item.title for item in generate.call_args.args[1]] == ["Closing source"]
    assert yahoo_indices.call_args.args[1].previous == prior
    payload = result.market_review_payload
    assert payload["date"] == day_iso and payload["title"].startswith(day_iso)
    assert "Wrong day generated title" not in result.report
    assert [row["title"] for row in payload["news"]] == ["Closing source"]
    assert [(row["code"], row["session_date"], row["current"], row["source"]) for row in payload["indices"]] == [
        ("SPX", day_iso, 102.0, "yfinance"),
    ]
    sectors = payload["us_sector_snapshot"]
    assert sectors["as_of_date"] == day_iso and sectors["previous_session_date"] == prior_iso
    assert datetime.fromisoformat(sectors["retrieved_at"]) == wall
    if target.month == 11:
        assert sectors["as_of"] == "2026-11-27T13:00:00-05:00"
    assert sectors["coverage"]["priced_sectors"] == 11
    assert persist.call_args.kwargs["replace_existing_review"] is True
    assert persist.call_args.kwargs["query_id"] == "close-stable-id"
    assert notifier.save_report_to_file.call_args.args[1] == f"market_review_{target:%Y%m%d}.md"


@pytest.mark.parametrize("target", [date(2026, 11, 26), date(2026, 11, 27)])
def test_holiday_is_rejected_and_verified_partial_close_archives_without_news_budget(monkeypatch, target):
    analyzer = _analyzer("us", "zh")
    now = datetime.fromisoformat("2026-11-30T08:30:00-05:00")
    partial = us_sector_snapshot.unavailable_us_sector_snapshot(now)
    partial["sectors"][0].update(status="available", previous_close=100.0, close=101.0, change_pct=1.0, provider="yfinance")
    monkeypatch.setattr(market_analyzer, "get_us_sector_snapshot", Mock(return_value=partial))
    schedule, search, generate, persist = Mock(), Mock(), Mock(), Mock()
    monkeypatch.setattr(market_analyzer, "schedule_us_sector_news_refresh", schedule)
    monkeypatch.setattr(market_analyzer, "add_us_sector_news", lambda snapshot, **_: snapshot)
    fetch_indices = Mock(return_value={
        "^GSPC": {date(2026, 11, 25): 100.0, date(2026, 11, 27): 101.0},
        "^IXIC": {date(2026, 11, 25): 300.0},
    })
    monkeypatch.setattr(market_analyzer, "_fetch_yahoo", fetch_indices)
    monkeypatch.setattr(analyzer, "search_market_news", search)
    monkeypatch.setattr(analyzer, "generate_market_review", generate)
    monkeypatch.setattr(market_review, "MarketAnalyzer", lambda **_: analyzer)
    monkeypatch.setattr(market_review, "_persist_market_review_history", persist)
    notifier = Mock()

    result = market_review.run_market_review(
        notifier, config=analyzer.config, override_region="us", trigger_source="schedule",
        expected_us_session=target, review_time=now, send_notification=False, return_structured=True,
    )

    for side_effect in (schedule, search, generate, notifier.send):
        side_effect.assert_not_called()
    if target.day == 26:
        assert result is None
        fetch_indices.assert_not_called()
        persist.assert_not_called()
        notifier.save_report_to_file.assert_not_called()
    else:
        archived = result.market_review_payload["us_sector_snapshot"]
        assert archived["as_of_date"] == "2026-11-27" and archived["status"] == "partial"
        assert archived["coverage"]["priced_sectors"] == 1 and len(archived["sectors"]) == 11
        assert [(row["code"], row["session_date"], row["current"]) for row in result.market_review_payload["indices"]] == [
            ("SPX", "2026-11-27", 101.0),
        ]
        assert "行情覆盖 1/11" in result.report
        sector_review = result.market_review_payload["us_sector_review"]
        assert sector_review["coverage"]["priced"] == 1 and sector_review["spread_pp"] is None
        assert sector_review["next_session_date"] == "2026-11-30"
        assert "美股板块分化与下一交易日" in result.report
        assert persist.call_args.kwargs["market_review_payload"]["us_sector_review"] == sector_review
        persist.assert_called_once()
        notifier.save_report_to_file.assert_called_once()


def test_us_sector_review_uses_paired_closes_and_only_dated_publisher_links():
    captured_at = datetime.fromisoformat("2026-11-27T13:16:00-05:00")
    snapshot = us_sector_snapshot.unavailable_us_sector_snapshot(captured_at)
    rows = {row["symbol"]: row for row in snapshot["sectors"]}
    for symbol, close, change in [("XLK", 102.5, 2.5), ("XLE", 98.25, -1.75), ("XLF", 100, 0), ("XLY", 100, 7)]:
        rows[symbol].update(status="available", provider="yfinance", previous_close=100, close=close, change_pct=change)
    rows["XLK"]["news_evidence"] = [
        {"url": "https://www.reuters.com/markets/synthetic-tech/", "title": "Technology stocks rose on earnings",
         "relationship": "reported_explanation", "published_at": "2026-11-27T13:05:00-05:00"},
        {"url": "https://www.reuters.com/markets/late-recap/", "title": "This was filed after review",
         "relationship": "reported_explanation", "published_at": "2026-11-27T13:17:00-05:00"},
    ]
    rows["XLE"]["news_evidence"] = [
        {"url": "https://www.cnbc.com/markets/synthetic-energy/", "title": "Energy-sector coverage",
         "relationship": "context", "published_at": "2026-11-27T12:25:00-05:00"},
    ]
    rows["XLF"]["news_evidence"] = [
        {"url": "https://example.org/unverified-publisher/", "title": "Unknown publisher",
         "relationship": "context", "published_at": "2026-11-27T12:25:00-05:00"},
    ]
    review = us_sector_news.build_us_sector_review(snapshot, review_time=captured_at)
    assert review["session_date"] == "2026-11-27"
    assert review["previous_session_date"] == "2026-11-25"
    assert review["next_session_date"] == "2026-11-30"
    assert review["coverage"] == {"priced": 3, "total": 11, "attributed": 1, "context_only": 1, "without_news": 1}
    assert review["breadth"] == {"up": 1, "down": 1, "flat": 1}
    assert review["spread_pp"] == 4.25
    assert review["strongest"] == [{"symbol": "XLK", "change_pct": 2.5}]
    assert review["weakest"] == [{"symbol": "XLE", "change_pct": -1.75}]
    assert "XLY" in review["missing_symbols"]
    assert [(story["symbol"], story["relationship"], story["publisher"]) for story in review["catalysts"]] == [
        ("XLK", "reported_explanation", "Reuters"), ("XLE", "context", "CNBC"),
    ]
    assert "2026-11-30" in us_sector_news.format_us_sector_review(review, "en")
    assert "4.25 percentage points" in us_sector_news.format_us_sector_review(review, "en")
    assert us_sector_news.build_us_sector_review({**snapshot, "as_of_date": "2026-11-30"}) is None


def test_late_evidence_is_filtered_even_when_news_cache_has_already_seen_it(monkeypatch):
    captured_at = datetime.fromisoformat("2026-12-04T16:16:00-05:00")
    next_morning = datetime.fromisoformat("2026-12-07T08:30:00-05:00")
    snapshot = us_sector_snapshot.unavailable_us_sector_snapshot(captured_at)
    technology = next(row for row in snapshot["sectors"] if row["symbol"] == "XLK")
    technology.update(status="available", previous_close=100.0, close=101.0, change_pct=1.0, provider="yfinance")
    articles = tuple(
        us_sector_news._Article(
            f"Tech stocks jump on {identifier}", f"https://www.ft.com/content/{identifier}",
            "Financial Times", datetime.fromisoformat(when), "",
        )
        for identifier, when in [
            ("closing-guidance", "2026-12-04T16:15:00-05:00"),
            ("later-guidance", "2026-12-04T17:00:00-05:00"),
            ("after-window", "2026-12-04T20:01:00-05:00"),
            ("monday-news", "2026-12-07T08:00:00-05:00"),
        ]
    )
    monkeypatch.setattr(us_sector_news, "_utc_now", lambda: next_morning)
    monkeypatch.setattr(us_sector_news, "_load_saved_news", lambda *_: ())
    monkeypatch.setattr(us_sector_news, "_read_native_day", lambda *_: ("complete", ()))
    monkeypatch.setattr(us_sector_news, "_feed_articles", articles)

    def links_at(review_time):
        enriched = us_sector_news.add_us_sector_news(snapshot, review_time=review_time)
        row = next(row for row in enriched["sectors"] if row["symbol"] == "XLK")
        return {item["url"].rsplit("/", 1)[-1] for item in row["news_evidence"]}

    assert links_at(captured_at) == {"closing-guidance"}
    assert links_at(next_morning) == {"closing-guidance", "later-guidance"}


def test_friday_cache_is_safe_on_monday_before_open_but_never_relabels_monday_close(monkeypatch, tmp_path):
    path = tmp_path / "sector-cache.json"
    monkeypatch.setattr(us_sector_snapshot, "_cache_path", lambda: path)
    alpaca = Mock(side_effect=lambda window: {
        symbol: {window.previous: 100.0, window.latest: 102.0} for symbol in us_sector_snapshot._SYMBOLS
    })
    monkeypatch.setattr(us_sector_snapshot, "_fetch_alpaca", alpaca)
    yahoo = Mock(return_value={})
    monkeypatch.setattr(us_sector_snapshot, "_fetch_yahoo", yahoo)
    friday = datetime.fromisoformat("2026-11-27T13:20:00-05:00")
    first = us_sector_snapshot.get_us_sector_snapshot(friday)
    monkeypatch.setattr(us_sector_snapshot, "_memo", None)  # Simulate the Railway process restarting over the weekend.
    monday_open = datetime.fromisoformat("2026-11-30T08:30:00-05:00")
    assert us_sector_snapshot.get_us_sector_snapshot(monday_open) == first
    assert datetime.fromisoformat(first["retrieved_at"]) == friday
    alpaca.assert_called_once()

    alpaca.side_effect = None
    alpaca.return_value = {}
    monday_close = datetime.fromisoformat("2026-11-30T16:20:00-05:00")
    new = us_sector_snapshot.get_us_sector_snapshot(monday_close)
    assert (new["as_of_date"], new["previous_session_date"]) == ("2026-11-30", "2026-11-27")
    assert new["status"] == "unavailable"
    assert all(row["change_pct"] is None for row in new["sectors"])
