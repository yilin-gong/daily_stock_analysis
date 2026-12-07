"""Exercise the Home integration using independent calendar and release fixtures."""

import json
import sys
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from api.v1.schemas.home_attention import HomeAttentionResponse, HomeKeyDates
from src.config import Config
from src.services import home_attention, home_key_dates
from src.services.us_earnings_calendar import TrackedEarnings


ET = ZoneInfo("America/New_York")
DEC4 = date(2026, 12, 4)
FED_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
JOBS_URL = "https://www.bls.gov/news.release/empsit.htm"
HOUSE_URL = "https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=119632"
EARNINGS_URL = "https://finance.yahoo.com/quote/NVDA/analysis/"


def _snapshot(*events, **fields):
    return SimpleNamespace(events=events, status=fields.pop("status", "ready"), **fields)


def _macro(kind, month, day, *, source="bls"):
    return SimpleNamespace(
        id=f"{kind}:{day}", kind=kind, title=kind.upper(), date=day, reference_period=month,
        scheduled_at=datetime(day.year, day.month, day.day, 8, 30, tzinfo=ET),
        source_url=JOBS_URL if source == "bls" else "https://www.bea.gov/news/schedule",
    )


def _providers(monkeypatch, *, bls=None, fed=None, bea=None, hearings=None, results=None, earnings=None):
    calls = []
    def resolve(name):
        def provider(**kwargs):
            calls.append((name, kwargs))
            snapshot = sources.get(name)
            if isinstance(snapshot, Exception):
                raise snapshot
            return snapshot if snapshot is not None else _snapshot()
        return SimpleNamespace(**{methods[name]: provider})

    sources = {"fed": fed, "macro": bls, "bea": bea, "hearing": hearings}
    methods = {
        "fed": "get_us_fomc_calendar", "macro": "get_us_macro_calendar", "bea": "get_us_bea_calendar",
        "hearing": "get_us_hearing_calendar",
    }
    modules = {"us_fomc_calendar": "fed", "us_macro_calendar": "macro", "us_bea_calendar": "bea",
               "us_hearing_calendar": "hearing"}
    monkeypatch.setattr(home_key_dates, "import_module", lambda module: resolve(modules[module.rsplit(".", 1)[-1]]))

    def calendar_results(periods, **kwargs):
        calls.append(("results", (periods, kwargs)))
        return results if results is not None else SimpleNamespace(by_period={}, refresh_pending=False)

    def holding_results(symbols, **kwargs):
        calls.append(("earnings", (symbols, kwargs)))
        return earnings if earnings is not None else SimpleNamespace(
            items=[], pending_codes=set(), unavailable_codes=set(), checked_at=None,
        )

    monkeypatch.setitem(sys.modules, "src.services.us_key_date_results",
                        SimpleNamespace(get_bls_release_results=calendar_results))
    monkeypatch.setitem(sys.modules, "src.services.us_earnings_results",
                        SimpleNamespace(get_holding_earnings_results=holding_results))
    return calls


def test_market_wide_calendar_without_positions_and_gate_results_at_exact_release(monkeypatch):
    job = _macro("employment", "2026-11", DEC4)
    cpi = _macro("cpi", "2026-11", date(2026, 12, 10))
    next_jobs = _macro("employment", "2026-12", date(2027, 1, 8))
    fomc = SimpleNamespace(
        event_id="fomc:2026-12-08", title="FOMC meeting", starts_on=date(2026, 12, 8),
        ends_on=date(2026, 12, 9), source_url=FED_URL, status="scheduled",
    )
    calls = _providers(
        monkeypatch, fed=_snapshot(fomc), bls=_snapshot(job, cpi, next_jobs),
        bea=_snapshot(_macro("gdp", "2026-Q3", date(2026, 12, 23), source="bea")),
        results=SimpleNamespace(refresh_pending=False, by_period={
            ("employment", "2026-11"): [{
                "key": "nonfarm_payroll_change", "actual": 0, "previous": -10, "unit": "jobs",
                "reference_period": "2026-11", "previous_reference_period": "2026-10", "source_url": JOBS_URL,
            }],
            ("cpi", "2026-11"): [
                {"key": "cpi_yoy", "actual": 9, "unit": "percent", "source_url": JOBS_URL},
            ],
        }),
    )
    args = dict(config=Config(), holdings={}, watchlist=set(), cache_only=True)
    before, _ = home_key_dates.build_home_key_dates(now=datetime(2026, 12, 4, 8, 29, tzinfo=ET), **args)
    assert before["items"][0]["kind"] == "employment" and before["items"][0]["result_status"] == "awaiting_release"
    assert before["recent_items"] == []
    assert {name for name, _ in calls} == {"fed", "macro", "bea"}

    calls.clear()
    after, _ = home_key_dates.build_home_key_dates(now=datetime(2026, 12, 4, 8, 30, tzinfo=ET), **args)
    payload = HomeKeyDates.model_validate(after).model_dump(mode="json")
    assert payload["window_start"] == "2026-12-04" and payload["window_end"] == "2027-01-02"
    assert payload["recent_window_start"] == "2026-11-28" and payload["recent_window_end"] == "2026-12-04"
    assert payload["timezone"] == ET.key
    assert [event["kind"] for event in payload["items"]] == ["fomc", "cpi", "gdp"]
    assert payload["items"][0]["date_end"] == "2026-12-09" and payload["items"][0]["occurred_at"] is None
    assert payload["items"][1]["metrics"] == [] and payload["items"][1]["result_status"] == "scheduled"
    actual, = payload["recent_items"]
    assert actual["occurred_at"] == "2026-12-04T08:30:00-05:00" and actual["result_status"] == "published"
    assert actual["metrics"][0]["actual"] == 0 and actual["metrics"][0]["previous"] == -10
    assert actual["details"]["next_scheduled_at"] == "2027-01-08T08:30:00-05:00"
    assert actual["details"]["next_source_url"] == JOBS_URL
    assert next(kwargs for name, kwargs in calls if name == "macro")["end"] == date(2027, 2, 2)
    assert ("results", ([("employment", "2026-11")], {
        "config": args["config"], "now": datetime(2026, 12, 4, 8, 30, tzinfo=ET), "cache_only": True,
    })) in calls


def test_hearing_scope_real_updated_link_distinguishes_request_and_isolates_other_source(monkeypatch):
    date_of_hearing = date(2026, 12, 10)
    hearing = SimpleNamespace(
        id="house:119632", symbol="NVDA", name="NVIDIA", title="NVIDIA hearing",
        report_date=date_of_hearing, scheduled_at=datetime(2026, 12, 10, 14, tzinfo=ET),
        source="us_house", source_url=HOUSE_URL, status="scheduled", closed=True,
        witness="Jensen Huang", committee="Permanent Select Committee on Intelligence",
        summary="Closed hearing on the company's advanced computing technology.",
        summary_zh="闭门听证会。",
    )
    request = SimpleNamespace(
        id="house:requested", symbol="AMD", title="Requested appearance", report_date=date_of_hearing,
        source="us_house", source_url="https://intelligence.house.gov/news/letter", status="requested",
    )
    fake_link = SimpleNamespace(**{**hearing.__dict__, "id": "host-spoof", "source_url": "https://spoofhouse.gov/hearing"})
    calls = _providers(monkeypatch, bls=RuntimeError("unavailable upstream"),
                       hearings=_snapshot(hearing, request, fake_link))
    section, _ = home_key_dates.build_home_key_dates(
        config=Config(), now=datetime(2026, 12, 5, 9, tzinfo=ET), holdings={"NVDA": "NVIDIA"}, watchlist={"AMD"},
    )
    assert section["status"] == "partial"
    assert section["unavailable_sources"] == ["macro_bls", "issuer_hearings"]
    confirmed, requested = section["items"]
    assert confirmed["occurred_at"].isoformat() == "2026-12-10T14:00:00-05:00"
    assert confirmed["source_url"] == HOUSE_URL and confirmed["scope"] == "holding"
    assert confirmed["details"]["closed"] is True and confirmed["details"]["witness"] == "Jensen Huang"
    assert confirmed["details"]["event_topic_zh"] == "闭门听证会。"
    assert requested["occurred_at"] is None and requested["status"] == "requested" and requested["scope"] == "watchlist"
    assert all(event["date"] != date(2026, 12, 9) for event in section["items"])
    source_args = next(kwargs for name, kwargs in calls if name == "hearing")
    assert source_args["stock_codes"] == ["AMD", "NVDA"] and source_args["company_names"] == {"NVDA": "NVIDIA"}


def test_home_week_keeps_holding_denominator_and_merges_recent_earnings_by_exact_date(monkeypatch):
    upcoming_day = date(2026, 12, 9)
    recent_day = DEC4
    tracked = {
        "symbol": "NVDA", "name": "NVIDIA", "report_date": str(upcoming_day), "report_date_end": None,
        "date_certainty": "confirmed", "time_of_day": "after_close", "source": "nasdaq",
        "source_url": "https://www.nasdaq.com/market-activity/earnings?date=2026-12-09",
    }
    published = {
        "symbol": "NVDA", "report_date": str(recent_day), "date_certainty": "confirmed", "source": "yfinance",
        "source_url": EARNINGS_URL, "result_status": "published", "fiscal_period_end": "2026-10-31",
        "metrics": [
            {"key": "eps", "actual": 0.98, "consensus": 0.94, "unit": "per_share", "source_url": EARNINGS_URL},
            {"key": "revenue", "actual": 120, "unit": "amount", "source_url": "https://finnhub.io/docs/api"},
        ],
    }
    forecast = {
        **published, "report_date": str(upcoming_day), "result_status": "awaiting_release",
        "metrics": [{"key": "eps", "actual": 999, "consensus": 1.09, "unit": "per_share", "source_url": EARNINGS_URL}],
    }
    _providers(monkeypatch, earnings=SimpleNamespace(
        items=[published, forecast, {**published, "symbol": "AMD"}],
        pending_codes={"NVDA"}, unavailable_codes=set(), checked_at=None,
    ))
    monkeypatch.setattr(home_attention, "_read_holdings", lambda *_a, **_kw: {"NVDA": "NVIDIA"})
    monkeypatch.setattr(home_attention, "_signal_events", lambda *_a: ([], home_attention._coverage("signals")))
    monkeypatch.setattr(home_attention, "_daily_events", lambda *_a, **_kw: ([], home_attention._coverage("daily_prices")))
    monkeypatch.setattr(home_attention, "get_tracked_us_earnings", lambda *_a, **_kw: TrackedEarnings(events=[tracked]))
    now = datetime(2026, 12, 7, 9, tzinfo=ET)
    home = HomeAttentionResponse.model_validate(home_attention.build_home_attention(
        config=Config(), db_manager=object(), read_watchlist=lambda: ["AMD"], now=now,
    )).model_dump(mode="json")
    weekly = home["weekly_events"]
    assert (weekly["week_start"], weekly["week_end"]) == ("2026-12-07", "2026-12-11")
    coverage = next(check for check in weekly["coverage"] if check["source"] == "earnings")
    assert (coverage["checked_count"], coverage["requested_count"]) == (1, 1)
    weekly_event, = weekly["items"]
    assert weekly_event["id"] == "earnings:NVDA:2026-12-09"
    assert weekly_event["details"]["metrics"][0]["consensus"] == 1.09
    assert weekly_event["details"]["metrics"][0]["actual"] is None
    after, = home["key_dates"]["recent_items"]
    assert after["id"] == "earnings:NVDA:2026-12-04" and after["result_status"] == "published"
    assert after["metrics"][0]["actual"] == 0.98
    assert after["metrics"][1]["actual"] == 120 and after["metrics"][1]["source_url"] == "https://finnhub.io/docs/api"
    assert any(row["source"] == "earnings_results" and row["refresh_pending"] for row in home["key_dates"]["coverage"])


def test_static_openapi_lists_typed_recent_dates_and_next_release():
    spec_path = Path(__file__).resolve().parents[1] / "docs" / "architecture" / "api_spec.json"
    schema = json.loads(spec_path.read_text())["components"]["schemas"]
    runtime = HomeAttentionResponse.model_json_schema(ref_template="#/components/schemas/{model}", mode="serialization")
    definitions = runtime.pop("$defs")
    assert schema["HomeAttentionResponse"] == runtime
    for name in ("HomeKeyDates", "HomeKeyDate", "HomeKeyDateDetails", "HomeKeyDateMetric"):
        assert schema[name] == definitions[name]
