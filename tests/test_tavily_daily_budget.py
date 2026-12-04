from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from src.search_service import SearchService, TavilySearchProvider
from src.services import tavily_daily_budget as budget


def test_atomic_daily_limit_persists_across_processes_and_resets_at_new_york_midnight(tmp_path, monkeypatch):
    db_path = tmp_path / "analysis.db"
    db_path.touch()
    monkeypatch.setattr(budget, "get_config", lambda: SimpleNamespace(database_path=db_path))
    before = datetime(2026, 12, 5, 4, 59, tzinfo=timezone.utc)
    after = datetime(2026, 12, 5, 5, 0, tzinfo=timezone.utc)

    with ThreadPoolExecutor(max_workers=8) as workers:
        reservations = list(workers.map(lambda _: budget.reserve_tavily_request(3, now=before), range(12)))

    assert sum(reservations) == 3
    env_file = tmp_path / "settings.env"
    env_file.touch()

    def reserve_in_process(stamp):
        result = subprocess.run(
            [sys.executable, "-c", (
                "import sys; from datetime import datetime; "
                "from src.services.tavily_daily_budget import reserve_tavily_request; "
                "print(reserve_tavily_request(3, now=datetime.fromisoformat(sys.argv[1])))"
            ), stamp.isoformat()],
            env={**os.environ, "ENV_FILE": str(env_file), "DATABASE_PATH": str(db_path)},
            capture_output=True, text=True, check=True, timeout=20,
        )
        return result.stdout.strip().splitlines()[-1] == "True"

    assert not reserve_in_process(before)
    with ThreadPoolExecutor(max_workers=4) as workers:
        assert sum(workers.map(reserve_in_process, [after] * 4)) == 3
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT market_day, request_count FROM tavily_daily_requests ORDER BY market_day").fetchall() == [
            ("2026-12-04", 3), ("2026-12-05", 3),
        ]


def test_missing_db_fails_closed_and_zero_disables_tavily(tmp_path, monkeypatch):
    missing_db = tmp_path / "unmounted.db"
    monkeypatch.setattr(budget, "get_config", lambda: SimpleNamespace(database_path=missing_db))
    monkeypatch.setenv("DSA_TAVILY_DAILY_REQUEST_LIMIT", "0")
    transport = Mock(side_effect=AssertionError("daily cap must be checked before transport"))
    monkeypatch.setattr("src.search_service.requests.post", transport)
    provider = TavilySearchProvider(["synthetic-a", "synthetic-b"])

    assert provider.search("zero").error_message == budget.TAVILY_BUDGET_ERROR
    monkeypatch.setenv("DSA_TAVILY_DAILY_REQUEST_LIMIT", "3")
    assert provider.search("unavailable DB", topic="news").error_message == budget.TAVILY_BUDGET_ERROR
    transport.assert_not_called()
    assert not missing_db.exists()


def test_blank_limit_keeps_original_behavior_and_unsafe_values_fail_closed(monkeypatch):
    monkeypatch.delenv("DSA_TAVILY_DAILY_REQUEST_LIMIT", raising=False)
    assert budget.tavily_daily_limit() is None
    monkeypatch.setenv("DSA_TAVILY_DAILY_REQUEST_LIMIT", "  ")
    assert budget.tavily_daily_limit() is None
    for value in ("-1", "unparseable"):
        monkeypatch.setenv("DSA_TAVILY_DAILY_REQUEST_LIMIT", value)
        assert budget.tavily_daily_limit() == 0


def test_tavily_counts_one_real_transport_and_does_not_charge_cache_hits(tmp_path, monkeypatch):
    db_path = tmp_path / "analysis.db"
    db_path.touch()
    monkeypatch.setattr(budget, "get_config", lambda: SimpleNamespace(database_path=db_path))
    monkeypatch.setenv("DSA_TAVILY_DAILY_REQUEST_LIMIT", "1")
    monkeypatch.delenv("DSA_CODEX_NEWS_ENABLED", raising=False)
    upstream = Mock()
    upstream.json.return_value = {"results": [{
        "title": "芯片制造行业近期活动", "content": "行业资讯。",
        "url": "https://example.com/chips", "published_date": datetime.now().date().isoformat(),
    }]}
    upstream_context = Mock()
    upstream_context.__enter__ = Mock(return_value=upstream)
    upstream_context.__exit__ = Mock(return_value=False)
    transport = Mock(return_value=upstream_context)
    monkeypatch.setattr("src.search_service.requests.post", transport)
    service = SearchService(tavily_keys=["synthetic-a", "synthetic-b"])

    assert service.search_topic_news("芯片").results
    assert service.search_topic_news("芯片").results
    assert not service.search_topic_news("新主题").results
    transport.assert_called_once()
    assert transport.call_args.kwargs["allow_redirects"] is False
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT request_count FROM tavily_daily_requests").fetchall() == [(1,)]
