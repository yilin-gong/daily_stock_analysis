"""Sector context preserves session, publisher, and price evidence."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.services import us_sector_news as news
from src.search_service import SearchResponse, SearchResult
from src.storage import DatabaseManager, IntelligenceItem, IntelligenceSource

_FETCH_AP_RECAPS = news._fetch_ap_market_recaps


def _stamp(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def _row(sector: str, symbol: str, pct: float, *, status: str = "available", as_of="2026-11-27") -> dict:
    return {"sector_id": sector, "symbol": symbol, "name": sector, "name_zh": "板块", "status": status,
            "as_of_date": as_of, "change_pct": pct, "provider": "alpaca_sip",
            "price_source_url": "https://docs.alpaca.markets/reference/stockbars"}


def _snapshot(*rows: dict) -> dict:
    return {"market": "us", "as_of_date": "2026-11-27", "previous_session_date": "2026-11-25", "sectors": list(rows)}


def _article(title: str, path: str, when: str) -> news._Article:
    return news._Article(title, f"https://www.ft.com/content/{path}", "Financial Times", _stamp(when), "")


@pytest.fixture(autouse=True)
def _isolate_feeds(monkeypatch, tmp_path):
    done = Event()
    done.set()
    monkeypatch.setattr(news, "_refresh_done", done)
    monkeypatch.setattr(news, "_last_started", None)
    monkeypatch.setattr(news, "_feeds_available", False)
    monkeypatch.setattr(news, "_feed_articles", ())
    monkeypatch.setattr(news, "_native_checks", {})
    monkeypatch.setattr(news, "_native_active", set())
    monkeypatch.setattr(news, "_native_cache_path", lambda: tmp_path / "search-cache.sqlite3")
    monkeypatch.setattr(news, "_utc_now", lambda: _stamp("2026-11-27T16:15:00-05:00"))
    monkeypatch.setattr(news, "_fetch_ap_market_recaps", lambda: ())
    close = {date(2026, 11, 25): _stamp("2026-11-25T16:00:00-05:00"),
             date(2026, 11, 27): _stamp("2026-11-27T13:00:00-05:00")}
    monkeypatch.setattr(news, "get_trading_session_close", lambda _market, day: close.get(day))


def test_first_party_rss_requires_publisher_link_and_real_publication_time():
    xml = b"""<rss><channel>
        <item><title>Tech stocks climb on earnings</title><link>https://www.ft.com/content/company</link>
          <pubDate>Fri, 27 Nov 2026 15:30:00 GMT</pubDate><description><![CDATA[<p>Publisher update.</p>]]></description></item>
        <item><title>Wrong host</title><link>https://ft.com.example.org/content/company</link>
          <pubDate>Fri, 27 Nov 2026 15:31:00 GMT</pubDate></item>
        <item><title>Unknown date</title><link>https://www.ft.com/content/date</link></item>
        <item><title>Unknown zone</title><link>https://www.ft.com/content/zone</link>
          <pubDate>Fri, 27 Nov 2026 15:31:00 -0000</pubDate></item>
      </channel></rss>"""
    articles = news._parse_publisher_rss(xml, "Financial Times", "ft.com")
    assert articles == (news._Article("Tech stocks climb on earnings", "https://www.ft.com/content/company",
                                       "Financial Times", _stamp("2026-11-27T15:30:00Z"), "Publisher update."),)


def test_attribution_requires_original_session_direction_and_same_sector_subject(monkeypatch):
    timed = "2026-11-27T12:15:00-05:00"
    items = (
        _article("Tech stocks climb on chip earnings", "explicit", timed),
        _article("Tech stocks fall due to rising yields", "opposite", timed),
        _article("Energy stocks rally on oil prices alongside tech stocks", "other-subject", timed),
        _article("Tech stocks rise on Friday amid a policy report", "on-friday", timed),
        _article("Tech stocks jump due to easing inflation", "old", "2026-11-25T15:59:00-05:00"),
        _article("Tech stocks climb due to better earnings", "next-day", "2026-11-28T10:00:00-05:00"),
        _article("Tech stocks jump on earnings in after-hours trading", "extended", "2026-11-27T14:00:00-05:00"),
    )
    monkeypatch.setattr(news, "_load_saved_news", lambda *args: ())
    original = _snapshot(_row("information_technology", "XLK", 1.3), _row("energy", "XLE", 0.5))
    monkeypatch.setattr(news, "_feed_articles", items)

    tech, energy = news.add_us_sector_news(original)["sectors"]
    assert tech["news_evidence"][0]["url"].endswith("/explicit")
    assert tech["news_evidence"][0]["relationship"] == "reported_explanation"
    assert energy["news_evidence"][0]["url"].endswith("/other-subject")
    assert energy["news_evidence"][0]["relationship"] == "reported_explanation"
    close = _stamp("2026-11-27T13:00:00-05:00")
    for item in items[1:4]:
        assert news._article_evidence(item, "information_technology", 1.3, close) == ("context", None)
    assert all(not item["url"].endswith(("/old", "/next-day", "/extended")) for item in tech["news_evidence"])
    assert "news_status" not in original["sectors"][0]


def test_native_metadata_is_optional_and_prices_must_match_the_session(monkeypatch):
    monkeypatch.setattr(news, "_load_saved_news", lambda *args: ())
    original = _snapshot(_row("information_technology", "XLK", -0.25),
                         _row("information_technology", "STL", -3.6, status="stale"),
                         _row("information_technology", "OLD", -8.9, as_of="2026-11-25"))
    report_candidates = [
        {"title": "Tech stocks fall after a chip earnings call", "url": "https://www.ft.com/content/session-recap",
         "published_date": "2026-11-27T13:25:00-05:00", "source_metadata_verified": True},
        {"title": "Tech stocks fall due to weak chip earnings", "url": "https://www.reuters.com/markets/synthetic",
         "published_date": "2026-11-27T12:00:00-05:00", "source_metadata_verified": False},
        {"title": "Tech stocks fall due to a report", "url": "https://www.reuters.com/markets/no-precision",
         "published_date": "2026-11-27", "source_metadata_verified": True},
    ]
    result = news.add_us_sector_news(original, report_news=report_candidates)
    verified, stale, old = result["sectors"]
    assert [item["relationship"] for item in verified["news_evidence"]] == ["context"]
    assert verified["news_evidence"][0]["url"].endswith("/session-recap")
    assert stale["news_evidence"] == old["news_evidence"] == []
    markdown = news.format_us_sector_snapshot(result, "en")
    assert "2026-11-27" in markdown and "2026-11-25" in markdown
    assert "[Alpaca SIP](<https://docs.alpaca.markets/reference/stockbars>)" in markdown
    assert "Prices: 1/11" in markdown and "Missing ETF prices" in markdown
    assert "STL" not in markdown and "OLD" not in markdown
    assert "-3.60%" not in markdown and "-8.90%" not in markdown
    assert "Contemporaneous coverage" in markdown and "2026-11-27 13:25 EST" in markdown


def test_roundup_uses_the_original_sector_clause_when_the_title_is_broad(monkeypatch):
    source = news._Article("Stocks end a holiday-shortened week mixed", "https://www.ft.com/content/roundup",
                           "Financial Times", _stamp("2026-11-27T14:02:00-05:00"),
                           "The S&P 500 finished lower. The S&P 500's tech sector fell due to weak chip earnings. Energy stocks climbed.")
    monkeypatch.setattr(news, "_load_saved_news", lambda *args: ())
    monkeypatch.setattr(news, "_feed_articles", (source,))
    snapshot = _snapshot(_row("information_technology", "XLK", -0.4), _row("energy", "XLE", 0.3))

    tech, energy = news.add_us_sector_news(snapshot)["sectors"]
    assert tech["news_evidence"][0]["relationship"] == "reported_explanation"
    assert tech["news_evidence"][0]["summary"] == "The S&P 500's tech sector fell due to weak chip earnings."
    assert energy["news_evidence"][0]["relationship"] == "context"
    assert energy["news_evidence"][0]["summary"] == "Energy stocks climbed."


def test_ap_roundup_proves_original_publication_and_subgroup_context(monkeypatch):
    path = "/article/stocks-markets-sector-abcdef0123456789abcdef0123456789"
    hub = f'<a href="https://fake.test{path}">Unsafe</a><a href="{path}?ref=hub">Market recap</a>'
    assert news._ap_market_article_links(hub.encode()) == (f"https://apnews.com{path}",)
    url = f"https://apnews.com{path}"
    page = f'''<html><head><script type="application/ld+json">{{"@type":"NewsArticle", "url":"{url}",
        "headline":"Sharp drops in AI stocks weigh on Wall Street", "datePublished":"2026-11-27T12:00:00Z",
        "dateModified":"2026-11-27T19:55:00Z"}}</script></head><body><div class="RichTextStoryBody">
        <div><p>Stocks tied to the artificial intelligence industry fell as investors considered weaker revenues.</p></div>
        </div></body></html>'''
    article = news._parse_ap_market_article(page.encode(), url)
    assert article is not None
    monkeypatch.setattr(news, "_load_saved_news", lambda *args: ())
    monkeypatch.setattr(news, "_feed_articles", (article,))
    [row] = news.add_us_sector_news(_snapshot(_row("information_technology", "XLK", -1.4)))["sectors"]
    [evidence] = row["news_evidence"]
    assert evidence["relationship"] == "context"
    assert evidence["published_at"] == "2026-11-27T07:00:00-05:00"
    assert evidence["updated_at"] == "2026-11-27T14:55:00-05:00"
    assert evidence["summary"].startswith("Stocks tied to the artificial intelligence")


def test_ap_hub_can_recover_previous_us_session_when_top_recap_is_already_newer(monkeypatch):
    current = f"https://apnews.com/article/stocks-markets-current-{'1' * 32}"
    previous = f"https://apnews.com/article/stocks-markets-prior-{'2' * 32}"
    older = f"https://apnews.com/article/stocks-markets-older-{'3' * 32}"
    requests = []

    def read(url, **_):
        requests.append(url)
        if url == news._AP_HUB:
            return f'<a href="{current}">Current</a><a href="{current}?duplicate">Duplicate</a><a href="{previous}">Prior</a><a href="{older}">Older</a>'.encode()
        if url == current:
            return b'<html><body>Unusable new recap</body></html>'
        return f'''<html><head><script type="application/ld+json">{{"@type":"NewsArticle","url":"{previous}",
          "headline":"Market turmoil hits tech again","datePublished":"2026-11-27T05:02:19Z",
          "dateModified":"2026-11-27T19:54:39Z"}}</script></head><body><div class="RichTextStoryBody">
          <p>Stocks fell on Wall Street as Nvidia and other artificial intelligence stocks weighed down the market.</p>
        </div></body></html>'''.encode()

    monkeypatch.setattr(news, "_read_publisher_page", read)
    [article] = _FETCH_AP_RECAPS()
    assert set(requests) == {news._AP_HUB, current, previous}
    assert article.url == previous
    match = news._article_evidence(article, "information_technology", -1, _stamp("2026-11-27T13:00:00-05:00"))
    assert match == ("context", "Stocks fell on Wall Street as Nvidia and other artificial intelligence stocks weighed down the market.")


def test_original_direct_sector_clause_survives_duplicate_rss_and_is_saved_in_review(monkeypatch):
    stamp = "2026-11-27T12:30:00-05:00"
    duplicate = _article("Wall Street closed a shortened holiday session", "same-roundup", stamp)
    title = "Wall Street closed a shortened holiday session"
    content = "Indexes were mixed, while Technology shares led the declines as investors reacted to weak chip earnings."
    monkeypatch.setattr(news, "_load_saved_news", lambda *args: ())
    monkeypatch.setattr(news, "_feed_articles", (duplicate,))
    snapshot = _snapshot({**_row("information_technology", "XLK", -1.0), "close": 99.0, "previous_close": 100.0})
    snapshot["as_of"] = "2026-11-27T13:00:00-05:00"
    rows = [
        {"title": title, "url": duplicate.url + "?utm_source=report", "published_date": stamp,
         "updated_at": "2026-11-27T13:30:00-05:00", "source_metadata_verified": True, "snippet": content},
        {"title": "Tech shares fell due to weak earnings", "url": "https://www.ft.com/content/premarket-early",
         "published_date": "2026-11-27T08:30:00-05:00", "source_metadata_verified": True},
    ]
    enriched = news.add_us_sector_news(snapshot, report_news=rows)
    linked = enriched["sectors"][0]["news_evidence"]
    assert [item["relationship"] for item in linked] == ["reported_explanation", "context"]
    assert linked[0]["summary"] == "while Technology shares led the declines as investors reacted to weak chip earnings."
    review = news.build_us_sector_review(enriched)
    assert review["coverage"]["attributed"] == 1
    assert review["catalysts"][0]["summary"] == linked[0]["summary"]
    assert review["catalysts"][0]["updated_at"] == "2026-11-27T13:30:00-05:00"


def test_saved_publisher_rows_are_reused_and_untrusted_feeds_are_not(tmp_path):
    db = DatabaseManager(f"sqlite:///{tmp_path / 'sector-news.db'}")
    with db.get_session() as session:
        for feed_url, item_url in (
            ("https://www.ft.com/us-equities?format=rss", "https://www.ft.com/content/real-sector"),
            ("https://untrusted.test/rss", "https://www.ft.com/content/fabricated-sector"),
        ):
            source = IntelligenceSource(name=feed_url, url=feed_url, source_type="rss", enabled=True, scope_type="market", market="us")
            session.add(source)
            session.flush()
            session.add(IntelligenceItem(source_id=source.id, source_type="rss", title="Tech stocks climb on earnings",
                                         url=item_url, published_at=datetime(2026, 11, 27, 14, 30), scope_type="market", market="us"))
        session.commit()

    [row] = news.add_us_sector_news(_snapshot(_row("information_technology", "XLK", 0.7)), db_manager=db)["sectors"]
    assert [item["url"].split("/")[-1] for item in row["news_evidence"]] == ["real-sector"]
    assert row["news_evidence"][0]["published_at"] == "2026-11-27T09:30:00-05:00"


def test_free_feed_refresh_is_coalesced_and_does_not_block_enrichment(monkeypatch):
    fetch_started, finish_fetch = Event(), Event()
    calls = []

    def blocked_feed(url, *_source):
        calls.append(url)
        fetch_started.set()
        finish_fetch.wait(timeout=2)
        return ()

    monkeypatch.setattr(news, "_fetch_publisher_feed", blocked_feed)
    monkeypatch.setattr(news, "_load_saved_news", lambda *args: ())
    snapshot = _snapshot(_row("energy", "XLE", 0.3))
    news.schedule_us_sector_news_refresh()
    assert fetch_started.wait(timeout=1)
    try:
        news.schedule_us_sector_news_refresh()
        [row] = news.add_us_sector_news(snapshot)["sectors"]
        assert row["news_status"] == "pending"
        assert row["change_pct"] == 0.3
    finally:
        finish_fetch.set()
        assert news._refresh_done.wait(timeout=2)
    news.schedule_us_sector_news_refresh()
    assert sorted(calls) == sorted(news._PUBLIC_FEEDS)
    assert news.add_us_sector_news(snapshot)["sectors"][0]["news_status"] == "no_verified_news"


def test_report_shows_dates_and_missing_symbols_without_numeric_prices():
    snapshot = _snapshot(_row("utilities", "XLU", 98, status="missing"))
    snapshot["missing_symbols"] = ["XLY", "XLU"]
    text = news.format_us_sector_snapshot(snapshot)
    assert "2026-11-27" in text and "2026-11-25" in text
    assert "暂未取得可核实" in text and "XLY, XLU" in text
    assert "%" not in text


def test_multiple_workers_share_one_durable_native_attempt_and_receipt(monkeypatch):
    snapshot = _snapshot(_row("information_technology", "XLK", -0.3), _row("energy", "XLE", 0.8))
    monkeypatch.setattr(news, "_load_saved_news", lambda *args: ())
    calls = []

    def search(query, **kwargs):
        calls.append((query, kwargs))
        verified = SearchResult("Tech stocks fall due to chip earnings", "Publisher-provided description",
                                "https://www.reuters.com/markets/synthetic-verified", "Reuters",
                                publisher_published_at="2026-11-27T13:45:00-05:00")
        unverified = SearchResult("Energy stocks climb due to oil prices", "No original publication proof",
                                  "https://www.reuters.com/markets/synthetic-unverified", "Reuters")
        return SearchResponse(query, [verified, unverified], "codex_web")

    monkeypatch.setattr(news, "_get_native_provider", lambda: SimpleNamespace(is_available=True, search=search))
    day = snapshot["as_of_date"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: news._refresh_native_coverage(snapshot, day), range(2)))
    # The normal reader does not depend on any in-process worker state.
    news._refresh_native_coverage(snapshot, day)
    assert len(calls) == 1
    query, options = calls[0]
    assert day in query and "XLK" in query and "XLE" in query
    assert options["max_results"] == 4
    assert news._read_native_day(day)[0] == "complete"
    tech, energy = news.add_us_sector_news(snapshot)["sectors"]
    assert tech["news_evidence"][0]["relationship"] == "reported_explanation"
    assert energy["news_evidence"] == []


def test_no_native_cost_without_configuration_or_if_free_evidence_already_explains_move(monkeypatch):
    snapshot = _snapshot(_row("information_technology", "XLK", -0.3))
    monkeypatch.setattr(news, "_load_saved_news", lambda *args: ())

    def never_search(*args, **kwargs):
        pytest.fail("Unexpected paid search")

    day = snapshot["as_of_date"]
    monkeypatch.setattr(news, "_get_native_provider", lambda: SimpleNamespace(is_available=False, search=never_search))
    news._refresh_native_coverage(snapshot, day)
    assert news._read_native_day(day) == (None, [])

    article = _article("Tech stocks fall due to chip earnings", "free", "2026-11-27T12:34:00-05:00")
    monkeypatch.setattr(news, "_feed_articles", (article,))
    monkeypatch.setattr(news, "_get_native_provider", lambda: SimpleNamespace(is_available=True, search=never_search))
    news._refresh_native_coverage(snapshot, day)
    assert news._read_native_day(day) == (None, [])


def test_grouped_codex_covers_unexplained_sectors_even_when_one_free_source_has_a_driver(monkeypatch):
    from src.services.us_sector_snapshot import _SECTORS

    snapshot = _snapshot(*(_row(sector, symbol, index - 5) for index, (sector, _, symbol, _, _) in enumerate(_SECTORS)))
    day = snapshot["as_of_date"]
    free = _article("Tech stocks climb due to stronger chip earnings", "free-tech", "2026-11-27T12:45:00-05:00")
    monkeypatch.setattr(news, "_feed_articles", (free,))
    monkeypatch.setattr(news, "_load_saved_news", lambda *args: ())
    search = Mock(side_effect=lambda query, **_: SearchResponse(query, [], "codex_web"))
    monkeypatch.setattr(news, "_get_native_provider", lambda: SimpleNamespace(is_available=True, search=search))

    news._refresh_native_coverage(snapshot, day)
    news._refresh_native_coverage(snapshot, day)
    search.assert_called_once()
    query = search.call_args.args[0]
    assert "XLK" not in query
    assert all(symbol in query for _, _, symbol, _, _ in _SECTORS if symbol != "XLK")


def test_native_failure_does_not_retry_the_same_session_or_hide_prices(monkeypatch):
    snapshot = _snapshot(_row("information_technology", "XLK", -0.3))
    monkeypatch.setattr(news, "_load_saved_news", lambda *args: ())
    calls = []

    def search(query, **kwargs):
        calls.append(query)
        raise TimeoutError("synthetic")

    monkeypatch.setattr(news, "_get_native_provider", lambda: SimpleNamespace(is_available=True, search=search))
    day = snapshot["as_of_date"]
    news._refresh_native_coverage(snapshot, day)
    news._refresh_native_coverage(snapshot, day)
    assert len(calls) == 1
    assert news._read_native_day(day) == ("failed", [])
    [row] = news.add_us_sector_news(snapshot)["sectors"]
    assert row["change_pct"] == -0.3
    assert row["news_status"] == "unavailable"


def test_expanded_sector_attributions_cover_real_financial_phrasing_without_weakening_guardrails(monkeypatch):
    close = _stamp("2026-11-27T13:00:00-05:00")
    opened = _stamp("2026-11-27T09:30:00-05:00")
    timed = "2026-11-27T12:15:00-05:00"
    post_close = "2026-11-27T13:05:00-05:00"

    positive_cases = [
        ("energy", 1.5, "Energy stocks rose 1.5%, lifted by higher crude oil prices."),
        ("utilities", -1.2, "Utilities slumped 1.2%, pressured by rising Treasury yields."),
        ("financials", 0.9, "Financials climbed, boosted by stronger bank earnings."),
        ("energy", 1.1, "Higher crude oil prices lifted energy stocks."),
        ("information_technology", -1.6, "Weak chip guidance dragged down technology shares."),
        ("real_estate", -0.8, "Rising Treasury yields weighed on real estate stocks."),
    ]
    for sector, change, headline in positive_cases:
        item = _article(headline, "case", timed)
        assert news._article_evidence(item, sector, change, close, open_at=opened) == ("reported_explanation", None)

    negative_cases = [
        ("energy", 1.1, "Higher crude oil prices may lift energy stocks."),
        ("information_technology", 1.2, "It boosted technology stocks."),
        ("energy", 1.1, "Sector Update: Energy Stocks Rise Pre-Bell Tuesday on oil prices"),
        ("utilities", -1.0, "Utilities fell after a policy report"),
    ]
    for sector, change, headline in negative_cases:
        item = _article(headline, "neg", timed)
        evidence = news._article_evidence(item, sector, change, close, open_at=opened)
        assert evidence is None or evidence[0] != "reported_explanation"

    # Standalone sector words without a market move verb do not create noisy context matches.
    assert news._article_evidence(_article("Public utilities commission held a hearing", "noise", timed), "utilities", -0.5, close, open_at=opened) is None

    # Post-close Yahoo Finance sector updates with "Lower" / "Select Sector" phrasing are retained as context.
    yahoo_post = news._Article(
        "Sector Update: Healthcare Stocks Lower Late Afternoon",
        "https://finance.yahoo.com/healthcare/articles/sector-healthcare-stocks-lower-afternoon-123.html",
        "Yahoo Finance", _stamp(post_close),
        "Healthcare stocks were softer late Friday afternoon, with the NYSE Healthcare Index falling 0.4%.",
    )
    assert news._article_evidence(yahoo_post, "health_care", -0.4, close, open_at=opened)[0] == "context"

    staples = news._Article(
        "Sector Update: Consumer Stocks Decline Late Afternoon",
        "https://finance.yahoo.com/markets/stocks/articles/sector-consumer-stocks-decline-afternoon-123.html",
        "Yahoo Finance", _stamp(timed),
        "Consumer stocks were lower late Friday afternoon, with the State Street Consumer Staples Select Sector SPDR ETF down 0.5%.",
    )
    assert news._article_evidence(staples, "consumer_staples", -0.5, close, open_at=opened)[0] == "context"


def test_failed_public_feed_refresh_retries_after_short_cooldown_and_native_keeps_updated_at(monkeypatch):
    clock = [1000.0]
    calls = []

    def failing_feed(url, *_source):
        calls.append(url)
        raise ValueError("temporary outage")

    monkeypatch.setattr(news, "monotonic", lambda: clock[0])
    monkeypatch.setattr(news, "_fetch_publisher_feed", failing_feed)
    news.schedule_us_sector_news_refresh()
    assert news._refresh_done.wait(timeout=2)
    first_count = len(calls)
    assert first_count == len(news._PUBLIC_FEEDS)
    assert news._feeds_available is False

    # Still within failure retry cooldown: no duplicate fetch.
    clock[0] += news._FAILURE_RETRY_INTERVAL - 1
    news.schedule_us_sector_news_refresh()
    assert news._refresh_done.wait(timeout=2)
    assert len(calls) == first_count

    # After short failure cooldown (well before 30m cache interval): retries cleanly.
    clock[0] += 2
    news.schedule_us_sector_news_refresh()
    assert news._refresh_done.wait(timeout=2)
    assert len(calls) == 2 * first_count

    # Live-updated native recap published pre-market and updated after open qualifies for reported_explanation.
    snapshot = _snapshot(_row("energy", "XLE", 1.2))
    monkeypatch.setattr(news, "_load_saved_news", lambda *args: ())
    recap = SearchResult(
        "Energy stocks climbed on surging crude oil prices", "Publisher recap",
        "https://www.cnbc.com/2026/11/27/market-recap.html", "CNBC",
        publisher_published_at="2026-11-27T07:00:00-05:00",
        publisher_updated_at="2026-11-27T13:15:00-05:00",
    )
    monkeypatch.setattr(news, "_get_native_provider", lambda: SimpleNamespace(
        is_available=True, search=lambda query, **_: SearchResponse(query, [recap], "codex_web"),
    ))
    news._refresh_native_coverage(snapshot, snapshot["as_of_date"])
    [energy] = news.add_us_sector_news(snapshot)["sectors"]
    assert energy["news_evidence"][0]["relationship"] == "reported_explanation"
    assert energy["news_evidence"][0]["updated_at"] == "2026-11-27T13:15:00-05:00"


def test_persisted_public_rss_survives_cold_start_and_feeds_corroboration(monkeypatch):
    article = _article("Energy stocks climbed due to rising crude oil prices", "persisted-energy", "2026-11-27T12:40:00-05:00")
    news._save_public_feed_articles((article,))
    monkeypatch.setattr(news, "_feed_articles", ())
    monkeypatch.setattr(news, "_feeds_available", False)
    monkeypatch.setattr(news, "_load_saved_news", lambda *args: ())

    sources = news.cached_public_feed_sources()
    assert len(sources) == 1 and sources[0]["url"] == article.url

    [energy] = news.add_us_sector_news(_snapshot(_row("energy", "XLE", 1.3)))["sectors"]
    assert energy["news_status"] == "linked_context"
    assert energy["news_evidence"][0]["relationship"] == "reported_explanation"


def test_native_empty_or_failed_session_retries_once_after_cooldown_and_caps_at_two(monkeypatch):
    from datetime import timedelta

    snapshot = _snapshot(_row("information_technology", "XLK", -0.8))
    monkeypatch.setattr(news, "_load_saved_news", lambda *args: ())
    now = [_stamp("2026-11-27T13:16:00-05:00")]
    monkeypatch.setattr(news, "_utc_now", lambda: now[0])
    calls = []

    def search(query, **kwargs):
        calls.append(now[0])
        if len(calls) == 1:
            return SearchResponse(query, [], "codex_web")
        recap = SearchResult(
            "Tech stocks fell due to weak chip earnings", "Closing recap",
            "https://www.cnbc.com/2026/11/27/tech-close.html", "CNBC",
            publisher_published_at="2026-11-27T13:55:00-05:00",
        )
        return SearchResponse(query, [recap], "codex_web")

    monkeypatch.setattr(news, "_get_native_provider", lambda: SimpleNamespace(is_available=True, search=search))
    day = snapshot["as_of_date"]

    # First attempt at 13:16 returns empty.
    news._refresh_native_coverage(snapshot, day)
    assert len(calls) == 1

    # Immediate retry within cooldown is blocked.
    now[0] = now[0] + timedelta(minutes=20)
    news._refresh_native_coverage(snapshot, day)
    assert len(calls) == 1

    # After 45-minute cooldown, one bounded recovery attempt runs and succeeds.
    now[0] = now[0] + timedelta(minutes=30)
    news._refresh_native_coverage(snapshot, day)
    assert len(calls) == 2
    [tech] = news.add_us_sector_news(snapshot)["sectors"]
    assert tech["news_evidence"][0]["relationship"] == "reported_explanation"

    # Once populated (or at max attempts), later runs never search again.
    now[0] = now[0] + timedelta(hours=2)
    news._refresh_native_coverage(snapshot, day)
    assert len(calls) == 2


