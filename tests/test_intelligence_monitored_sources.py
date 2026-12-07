from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace

import pytest

from src.repositories.intelligence_repo import IntelligenceRepository
from src.services import intelligence_service as intelligence
from src.services import unusual_whales_social, wallstreetcn_news
from src.storage import DatabaseManager


@pytest.fixture
def monitored(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "monitor.sqlite"))
    DatabaseManager.reset_instance()
    database = DatabaseManager(f"sqlite:///{tmp_path / 'monitor.sqlite'}")
    config = SimpleNamespace(news_intel_auto_fetch_enabled=True, news_intel_max_items_per_source=10,
                             news_intel_retention_days=30, newsnow_base_url=None)
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    clock = SimpleNamespace(now=now)
    monkeypatch.setattr(intelligence, "_utc_now", lambda: clock.now)
    fetched = []

    def official(channel, *, limit):
        assert limit == 10
        fetched.append(channel)
        return (wallstreetcn_news.WallstreetCNNewsItem(
            item_id=4567, channel=channel, title="官方公开消息", summary="",
            url="https://wallstreetcn.com/livenews/4567", published_at=now.replace(tzinfo=timezone.utc),
        ),)

    def social(*, limit):
        assert limit == 10
        fetched.append("unusual_whales")
        return (unusual_whales_social.UnusualWhalesPost(
            post_id="1234567890987654321", title="Confirmed publisher mentions NVIDIA", summary="",
            url="https://x.com/unusual_whales/status/1234567890987654321",
            published_at=now.replace(tzinfo=timezone.utc), symbols=("NVDA",),
        ),)

    monkeypatch.setattr(wallstreetcn_news, "fetch_wallstreetcn_news", official)
    monkeypatch.setattr(unusual_whales_social, "fetch_unusual_whales_posts", social)
    try:
        yield intelligence.IntelligenceService(IntelligenceRepository(database), config), clock, fetched
    finally:
        DatabaseManager.reset_instance()


def test_background_monitor_persists_exact_channels_and_respects_durable_interval(monitored):
    service, clock, calls = monitored
    service.repo.create_source({"name": "Other RSS", "url": "https://example.org/rss", "source_type": "rss",
                                "enabled": True, "scope_type": "market", "market": "us"})
    templates = service.list_source_templates(source_type="wallstreetcn")["items"]
    assert {item["template_id"] for item in templates} == {"wallstreetcn-us-stock", "wallstreetcn-global"}
    assert service.refresh_due_monitored_sources() == {"fetched_count": 3, "saved_count": 3, "error_count": 0}
    assert calls == ["us-stock", "global", "unusual_whales"]

    copied_service = intelligence.IntelligenceService(IntelligenceRepository(service.repo.db), service.config)
    assert copied_service.refresh_due_monitored_sources() == {"fetched_count": 0, "saved_count": 0, "error_count": 0}
    # Both feeds can publish the same canonical item. Each feed keeps its own market scope.
    for market in ("global", "us"):
        rows = service.list_items(source_type="wallstreetcn", scope_type="market", market=market, published_days=1)
        item, = rows["items"]
        assert item["url"] == "https://wallstreetcn.com/livenews/4567" and item["scope_value"] is None
        assert item["published_at"].endswith("+00:00") and item["fetched_at"].endswith("+00:00")

    social, = service.list_items(source_type="unusual_whales", market="us", published_days=1)["items"]
    assert social["symbols"] == ["NVDA"] and social["scope_type"] == "market"
    assert service.list_items(scope_type="symbol", scope_value="NVDA", market="us")["total"] == 0
    assert service.list_items(market="us", exclude_source_types=("wallstreetcn", "unusual_whales"))["total"] == 0
    sources = service.list_sources(source_type="wallstreetcn")["items"]
    global_feed = next(item for item in sources if item["market"] == "global")
    service.repo.update_source_enabled(global_feed["id"], False)
    clock.now += timedelta(minutes=16)
    assert service.refresh_due_monitored_sources() == {"fetched_count": 2, "saved_count": 0, "error_count": 0}
    assert calls == ["us-stock", "global", "unusual_whales", "us-stock", "unusual_whales"]
    assert service.list_sources(source_type="wallstreetcn", enabled=False)["total"] == 1


def test_monitor_is_opt_in_and_preserves_previous_success_on_provider_error(monitored, monkeypatch):
    service, clock, calls = monitored
    service.config.news_intel_auto_fetch_enabled = False
    assert service.refresh_due_monitored_sources()["fetched_count"] == 0 and not calls
    assert service.list_sources(source_type="wallstreetcn")["total"] == 0
    service.config.news_intel_auto_fetch_enabled = True
    service.refresh_due_monitored_sources()
    old, = service.list_sources(source_type="wallstreetcn", market="us")["items"]

    def fail_only_us(channel, **kwargs):
        if channel == "us-stock":
            raise wallstreetcn_news.WallstreetCNNewsError("provider debug details")
        return ()

    monkeypatch.setattr(wallstreetcn_news, "fetch_wallstreetcn_news", fail_only_us)
    clock.now += timedelta(minutes=16)
    assert service.refresh_due_monitored_sources() == {"fetched_count": 2, "saved_count": 0, "error_count": 1}
    failed, = service.list_sources(source_type="wallstreetcn", market="us")["items"]
    assert failed["last_status"] == "failed" and failed["last_fetched_at"] == old["last_fetched_at"]
    assert failed["last_error"].startswith("fetch failed: official WallstreetCN feed unavailable (")
    assert "provider debug details" not in failed["last_error"]
    assert service.list_items(source_type="wallstreetcn", market="us")["total"] == 1
    assert service.refresh_due_monitored_sources()["error_count"] == 0


def test_previous_generic_outage_can_recover_on_the_shorter_deployed_interval(monitored):
    service, clock, calls = monitored
    service.refresh_due_monitored_sources()
    source = service.repo.get_source_by_name("华尔街见闻全球快讯")
    assert service.repo.claim_monitored_fetch(source, now=clock.now, interval=timedelta())
    service.repo.finish_monitored_fetch(source.id, claimed_at=clock.now, now=clock.now,
                                        error="fetch failed: official WallstreetCN feed unavailable")
    clock.now += timedelta(minutes=2)
    assert service.refresh_due_monitored_sources() == {"fetched_count": 1, "saved_count": 0, "error_count": 0}
    assert calls == ["us-stock", "global", "unusual_whales", "global"]


@pytest.mark.parametrize(("status", "reason", "retry_after", "wait"), [
    (504, "http_error", None, 120),
    (404, "http_status", None, 120),
    (None, "transport", None, 120),
    (403, "restricted", None, 900),
    (429, "rate_limited", 30, 900),
    (429, "rate_limited", 1800, 1800),
    (503, "http_error", 600, 600),
])
def test_monitor_failure_rechecks_at_the_safe_provider_specific_interval(
    monitored, monkeypatch, status, reason, retry_after, wait,
):
    service, clock, _ = monitored
    service.refresh_due_monitored_sources()
    source, = service.list_sources(source_type="unusual_whales", market="us")["items"]
    original = unusual_whales_social.fetch_unusual_whales_posts

    def down(**_):
        error = unusual_whales_social.UnusualWhalesSocialError("upstream body or credential must not be exposed")
        error.status_code, error.reason, error.retry_after_seconds = status, reason, retry_after
        raise error

    monkeypatch.setattr(unusual_whales_social, "fetch_unusual_whales_posts", down)
    clock.now += timedelta(minutes=15)
    with pytest.raises(intelligence.IntelligenceServiceError):
        service.fetch_source(source["id"], respect_monitor_interval=True)
    failed, = service.list_sources(source_type="unusual_whales", market="us")["items"]
    assert failed["last_status"] == "failed" and failed["last_fetched_at"] == source["last_fetched_at"]
    assert "credential" not in failed["last_error"]
    if status is not None:
        assert f"HTTP {status}" in failed["last_error"]
    assert service.list_items(source_type="unusual_whales")["total"] == 1

    monkeypatch.setattr(unusual_whales_social, "fetch_unusual_whales_posts", original)
    clock.now += timedelta(seconds=wait - 1)
    assert service.fetch_source(source["id"], respect_monitor_interval=True)["skipped"]
    if retry_after or status in {401, 403, 429}:
        assert service.fetch_source(source["id"])["skipped"]
    clock.now += timedelta(seconds=1)
    refreshed = service.fetch_source(source["id"], respect_monitor_interval=True)
    assert refreshed["fetched_count"] == 1 and refreshed["saved_count"] == 0


def test_manual_and_scheduled_fetch_coalesce_on_the_same_source_row(monitored, monkeypatch):
    service, _, _ = monitored
    source = service.create_source_from_template("wallstreetcn-us-stock")
    started, release = Event(), Event()

    def wait_for_task(*args, **kwargs):
        started.set()
        assert release.wait(2)
        return ()

    monkeypatch.setattr(wallstreetcn_news, "fetch_wallstreetcn_news", wait_for_task)
    with ThreadPoolExecutor(max_workers=1) as pool:
        scheduled = pool.submit(service.fetch_source, source["id"], respect_monitor_interval=True)
        try:
            assert started.wait(2)
            pending = service.list_sources(source_type="wallstreetcn")
            assert pending["items"][0]["last_status"] == "fetching" and pending["items"][0]["last_fetched_at"] is None
            assert service.fetch_source(source["id"])["skipped"] is True
        finally:
            release.set()
        assert scheduled.result(timeout=2)["ok"] is True
    assert service.list_sources(source_type="wallstreetcn")["items"][0]["last_status"] == "success"


@pytest.mark.parametrize("template_id,overrides", [
    ("wallstreetcn-us-stock", {"market": "global"}),
    ("wallstreetcn-global", {"scope_type": "symbol", "scope_value": "NVDA"}),
    ("unusual-whales-x", {"url": "https://x.com/different"}),
])
def test_monitored_types_only_accept_the_official_channel_and_scope(monitored, template_id, overrides):
    service, _, _ = monitored
    with pytest.raises(intelligence.IntelligenceServiceError):
        service.create_source_from_template(template_id, overrides)
