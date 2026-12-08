"""Point-in-time nominal closing prices and split evidence for valuation."""

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from src.services import operating_book_prices as prices
from src.storage import DatabaseManager


def instant(value):
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def epoch(value):
    return int(instant(value).timestamp())


def chart(rows, *, splits=(), regular_at="2024-11-29T13:00:01-05:00", **meta):
    return {"chart": {"result": [{
        "meta": {
            "symbol": "NVDA", "currency": "USD", "exchangeTimezoneName": "America/New_York", "dataGranularity": "1d",
            "firstTradeDate": epoch("1999-01-22T09:30:00-05:00"), "regularMarketTime": epoch(regular_at),
            "exchangeName": "NMS", "instrumentType": "EQUITY", **meta,
        },
        "timestamp": [epoch(stamp) for stamp, _ in rows],
        "indicators": {"quote": [{"close": [value for _, value in rows]}], "adjclose": [{"adjclose": [1] * len(rows)}]},
        "events": {"splits": {str(epoch(stamp)): {
            "date": epoch(stamp), "numerator": numerator, "denominator": denominator,
            "splitRatio": f"{numerator}:{denominator}",
        } for stamp, numerator, denominator in splits}},
    }], "error": None}}


@pytest.fixture
def db(tmp_path):
    DatabaseManager.reset_instance()
    db = DatabaseManager(f"sqlite:///{tmp_path / 'operating-book.db'}")
    yield db
    DatabaseManager.reset_instance()


def test_nominal_prices_undo_all_later_splits_without_leaking_future_days(db, monkeypatch):
    now = instant("2024-11-29T13:10:00-05:00")
    monkeypatch.setattr(prices, "_now", lambda: now)
    calls = []

    def load(ticker, start, observed_at):
        calls.append((ticker, start, observed_at))
        return chart((
            ("2024-05-31T09:30:00-04:00", 22.0), ("2024-06-03T09:30:00-04:00", 101.0),
            ("2024-06-07T09:30:00-04:00", 120.888), ("2024-06-10T09:30:00-04:00", 121.79),
            ("2024-11-29T09:30:00-05:00", 140.0),
        ), splits=(("2024-06-03T09:30:00-04:00", 1, 5), ("2024-06-10T09:30:00-04:00", 10, 1)))

    monkeypatch.setattr(prices, "_fetch_chart", load)
    prior = prices.load_operating_book_prices("nvda.US", as_of=instant("2024-06-07T16:10:00-04:00"), db_manager=db)

    assert prior.currency == "USD"
    assert [point.close for point in prior.prices.values()] == pytest.approx([44.0, 1010.0, 1208.88])
    assert tuple(split.session_date for split in prior.splits) == (date(2024, 6, 3),)
    assert prior.shares_multiplier(date(2024, 6, 1), date(2024, 6, 7)) == Decimal("0.2")
    assert prior.shares_multiplier(date(2024, 6, 7), date(2024, 6, 10)) is None

    current = prices.load_operating_book_prices("NVDA", as_of=now, db_manager=db)
    assert len(calls) == 1 and calls[0][0] == "NVDA" and calls[0][2] == now
    assert current.prices[date(2024, 6, 10)].close == pytest.approx(121.79)
    assert current.prices[date(2024, 11, 29)].source_url == "https://finance.yahoo.com/quote/NVDA/history/"
    assert current.shares_multiplier(date(2024, 6, 1), date(2024, 6, 10)) == Decimal(2)
    assert current.shares_multiplier(date(2024, 6, 10), date(2024, 6, 10)) == Decimal(1)
    assert current.shares_multiplier(date(1998, 1, 1), date(2024, 6, 10)) is None


def test_early_close_and_non_session_rows_are_dated_using_exchange_calendar(db, monkeypatch):
    now = instant("2024-12-02T17:00:00-05:00")
    monkeypatch.setattr(prices, "_now", lambda: now)
    monkeypatch.setattr(prices, "_fetch_chart", lambda *args: chart((
        ("2024-11-27T09:30:00-05:00", 130.0), ("2024-11-28T09:30:00-05:00", 900.0),
        ("2024-11-29T09:30:00-05:00", 140.0), ("2024-12-01T09:30:00-05:00", 950.0),
        ("2024-12-02T16:05:00-05:00", 999.0),
    ), regular_at="2024-12-02T16:00:01-05:00"))

    before = prices.load_operating_book_prices("NVDA", as_of=instant("2024-11-29T12:59:59-05:00"), db_manager=db)
    at = prices.load_operating_book_prices("NVDA", as_of=instant("2024-11-29T13:00:00-05:00"), db_manager=db)
    later = prices.load_operating_book_prices("NVDA", as_of=now, db_manager=db)
    assert list(before.prices) == [date(2024, 11, 27)]
    assert list(at.prices) == list(later.prices) == [date(2024, 11, 27), date(2024, 11, 29)]
    assert at.prices[date(2024, 11, 29)].closed_at == instant("2024-11-29T13:00:00-05:00")
    assert later.reason == "incomplete_price_history"


@pytest.mark.parametrize(("invalid", "reason"), [
    ({"symbol": "AAPL"}, "price_identity_unverified"), ({"currency": "CAD"}, "price_identity_unverified"),
    ({"exchangeTimezoneName": "Europe/London"}, "price_identity_unverified"),
    ({"instrumentType": "ETF"}, "unsupported_price_instrument"), ({"exchangeName": "PNK"}, "unsupported_price_instrument"),
])
def test_rejects_unverified_price_identity_or_instrument(db, monkeypatch, invalid, reason):
    now = instant("2024-11-29T13:10:00-05:00")
    monkeypatch.setattr(prices, "_now", lambda: now)
    monkeypatch.setattr(prices, "_fetch_chart", lambda *args: chart((("2024-11-29T09:30:00-05:00", 140),), **invalid))

    result = prices.load_operating_book_prices("NVDA", as_of=now, db_manager=db)

    assert result.reason == reason
    assert result.prices == {} and result.splits == ()


def test_rejects_one_bad_split_and_ignores_conflicting_duplicate_quotes(db, monkeypatch):
    now = instant("2024-11-29T13:10:00-05:00")
    monkeypatch.setattr(prices, "_now", lambda: now)
    rows = (("2024-11-27T09:30:00-05:00", 130.0), ("2024-11-29T09:30:00-05:00", 140.0),
            ("2024-11-29T09:30:00-05:00", 999.0))
    bad = chart(rows, splits=(("2024-11-29T09:30:00-05:00", 3, 2),))
    next(iter(bad["chart"]["result"][0]["events"]["splits"].values()))["splitRatio"] = "2:1"
    labels = prices.get_trading_dates("us", date(2024, 11, 26), date(2024, 11, 29))
    calendar = {day.date(): prices.get_trading_session_close("us", day.date()) for day in labels}
    parameters = {"calendar": calendar, "observed_at": now}

    rejected = prices._parse_chart(bad, "NVDA", date(2024, 11, 26), date(2024, 11, 29), **parameters)
    accepted = prices._parse_chart(chart(rows), "NVDA", date(2024, 11, 26), date(2024, 11, 29), **parameters)

    assert rejected.reason == "price_split_basis_unverified" and rejected.prices == {}
    assert accepted.prices == {date(2024, 11, 27): 130.0}


def test_restart_reads_own_symbol_cache_and_transient_failure_keeps_verified_prices(db, monkeypatch):
    first = instant("2024-11-29T13:10:00-05:00")
    second = instant("2024-12-02T17:00:00-05:00")
    monkeypatch.setattr(prices, "_now", lambda: first)
    monkeypatch.setattr(prices, "_fetch_chart", lambda *args: chart((("2024-11-29T09:30:00-05:00", 140),)))
    original = prices.load_operating_book_prices("NVDA", as_of=first, db_manager=db)
    db_path = db._db_url
    DatabaseManager.reset_instance()
    restarted = DatabaseManager(db_path)
    attempts = []

    def unavailable(ticker, *_):
        attempts.append(ticker)
        return None

    monkeypatch.setattr(prices, "_fetch_chart", unavailable)
    assert prices.load_operating_book_prices("NVDA", as_of=first, db_manager=restarted) == original
    monkeypatch.setattr(prices, "_now", lambda: second)
    latest = prices.load_operating_book_prices("NVDA", as_of=second, db_manager=restarted)
    assert latest.prices == original.prices and latest.coverage_end == first.date()
    assert prices.load_operating_book_prices("NVDA", as_of=second, db_manager=restarted) == latest
    assert prices.load_operating_book_prices("AAPL", as_of=second, db_manager=restarted).prices == {}
    assert attempts == ["NVDA", "AAPL"]


def test_missing_calendar_and_unaware_cutoff_do_not_contact_provider(db, monkeypatch):
    monkeypatch.setattr(prices, "get_trading_dates", lambda *args: None)
    monkeypatch.setattr(prices, "_fetch_chart", lambda *args: pytest.fail("unexpected provider request"))

    assert prices.load_operating_book_prices("NVDA", as_of=datetime(2024, 12, 2), db_manager=db).reason == "price_cutoff_unverified"
    assert prices.load_operating_book_prices("NVDA", as_of=instant("2024-12-02T17:00:00-05:00"), db_manager=db).reason == "price_calendar_unavailable"


def test_exchange_close_cannot_make_provider_intraday_row_final(db, monkeypatch):
    now = instant("2024-11-29T13:10:00-05:00")
    monkeypatch.setattr(prices, "_now", lambda: now)
    monkeypatch.setattr(prices, "_fetch_chart", lambda *args: chart((
        ("2024-11-27T09:30:00-05:00", 130.0), ("2024-11-29T09:30:00-05:00", 140.0),
    ), regular_at="2024-11-29T12:59:59-05:00"))

    result = prices.load_operating_book_prices("NVDA", as_of=now, db_manager=db)

    assert list(result.prices) == [date(2024, 11, 27)]
    assert result.status == "partial"
    assert result.shares_multiplier(date(2024, 11, 27), date(2024, 11, 29)) is None


def test_partial_refresh_retains_dated_prices_only_with_matching_prior_split_evidence(db, monkeypatch):
    first = instant("2024-11-29T13:10:00-05:00")
    second = instant("2024-12-02T17:00:00-05:00")
    monkeypatch.setattr(prices, "_now", lambda: first)
    monkeypatch.setattr(prices, "_fetch_chart", lambda *args: chart((("2024-11-29T09:30:00-05:00", 140.0),)))
    prior = prices.load_operating_book_prices("NVDA", as_of=first, db_manager=db)
    monkeypatch.setattr(prices, "_now", lambda: second)
    monkeypatch.setattr(prices, "_fetch_chart", lambda *args: chart(
        (("2024-12-02T09:30:00-05:00", 145.0),), regular_at="2024-12-02T16:00:01-05:00",
    ))

    refreshed = prices.load_operating_book_prices("NVDA", as_of=second, db_manager=db)

    assert list(refreshed.prices) == [date(2024, 11, 29), date(2024, 12, 2)]
    assert refreshed.prices[date(2024, 11, 29)] == prior.prices[date(2024, 11, 29)]
    original_edition = prices._Edition(date(2020, 1, 1), date(2024, 11, 29), date(1999, 1, 22), {date(2024, 11, 29): 140.0})
    corrected_actions = prices._Edition(
        date(2020, 1, 1), date(2024, 12, 2), date(1999, 1, 22), {date(2024, 12, 2): 145.0},
        (prices.OperatingBookSplit(date(2024, 11, 29), Decimal(2)),),
    )
    assert prices._retain_prior_prices(original_edition, corrected_actions) == corrected_actions
