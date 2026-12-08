"""News shown on a historical report follows that report's stock and save time."""

from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

from api.v1.endpoints.history import get_history_news
from src.services.history_service import HistoryService
from src.storage import AnalysisHistory, DatabaseManager, NewsIntel


@pytest.fixture
def archive():
    db = DatabaseManager(db_url="sqlite:///:memory:")
    try:
        yield db
    finally:
        DatabaseManager.reset_instance()


@pytest.fixture
def saved_at():
    return datetime(2026, 12, 7, 15)


def insert_report(db, code, query, when, *, news=None):
    with db.get_session() as session:
        row = AnalysisHistory(code=code, query_id=query, created_at=when, report_type="detailed", news_content=news)
        session.add(row)
        session.flush()
        record_id = row.id
        session.commit()
    return record_id


def insert_news(db, title, code, query, fetched, published):
    with db.get_session() as session:
        session.add(NewsIntel(
            code=code, query_id=query, title=title, provider="finnhub",
            url=f"https://example.test/{title.replace(' ', '-')}",
            fetched_at=fetched, published_date=published,
        ))
        session.commit()


def response_titles(db, record_id, limit=20):
    response = get_history_news(str(record_id), limit=limit, db_manager=db)
    assert response.total == len(response.items)
    return [row.title for row in response.items]


def test_same_batch_news_is_filtered_before_limit_by_exact_stock_and_time(archive, saved_at):
    record_id = insert_report(archive, "AAPL", "shared-batch", saved_at)
    insert_report(archive, "TSLA", "shared-batch", saved_at + timedelta(minutes=1))
    insert_news(archive, "Apple alias", "AAPL.US", "shared-batch", saved_at - timedelta(hours=2),
                saved_at - timedelta(hours=3))
    insert_news(archive, "Wrong stock", "TSLA", "shared-batch", saved_at - timedelta(minutes=2),
                saved_at - timedelta(minutes=3))
    insert_news(archive, "Later fetch", "AAPL", "shared-batch", saved_at + timedelta(minutes=30),
                saved_at - timedelta(minutes=30))
    insert_news(archive, "Later publication", "AAPL", "shared-batch", saved_at - timedelta(minutes=1),
                saved_at + timedelta(minutes=30))

    assert response_titles(archive, record_id, limit=1) == ["Apple alias"]
    assert [row["title"] for row in HistoryService(archive).get_news_intel_by_record_id(record_id)] == ["Apple alias"]


def test_archive_fallback_is_anchored_to_selected_report_and_rejects_later_news(archive, saved_at):
    record_id = insert_report(archive, "BRK.B", "shared-batch", saved_at)
    insert_report(archive, "NVDA", "shared-batch", saved_at + timedelta(minutes=2))
    insert_news(archive, "Earlier same asset", "BRK-B.US", "older-run", saved_at - timedelta(minutes=45),
                saved_at - timedelta(hours=1))
    insert_news(archive, "Different share class", "BRK.A", "older-run", saved_at - timedelta(minutes=4),
                saved_at - timedelta(minutes=5))
    insert_news(archive, "Wrong batch asset", "NVDA", "older-run", saved_at - timedelta(minutes=2),
                saved_at - timedelta(minutes=3))
    insert_news(archive, "Later fetched", "BRK.B", "different-run", saved_at + timedelta(minutes=30),
                saved_at - timedelta(minutes=20))
    insert_news(archive, "Later published", "BRK.B", "different-run", saved_at - timedelta(minutes=1),
                saved_at + timedelta(minutes=30))
    insert_news(archive, "Unknown publication", "BRK.B", "different-run", saved_at - timedelta(minutes=2), None)

    assert response_titles(archive, record_id, limit=1) == ["Earlier same asset"]
    assert response_titles(archive, record_id) == ["Earlier same asset"]


def test_report_with_no_query_id_can_recover_only_confident_same_stock_news(archive, saved_at):
    record_id = insert_report(archive, "NVDA", None, saved_at)
    insert_news(archive, "Known earlier news", "NVDA", None, saved_at - timedelta(minutes=5),
                saved_at - timedelta(minutes=10))
    insert_news(archive, "Unknown same stock", "NVDA", None, saved_at - timedelta(minutes=1), None)
    insert_news(archive, "Unlinked other stock", "AAPL", None, saved_at - timedelta(minutes=1), None)

    assert response_titles(archive, record_id, limit=1) == ["Known earlier news"]
    assert response_titles(archive, 9999) == []


def test_failed_linked_lookup_preserves_frozen_news_or_surfaces_failure(archive, saved_at, monkeypatch):
    saved_news = (
        "## 本地资讯证据池（Apple/AAPL）\n"
        "1. Frozen Apple headline（Apple / 2026-12-07）\n"
        "   来源：https://example.test/frozen-apple"
    )
    frozen_id = insert_report(archive, "AAPL", "aapl", saved_at, news=saved_news)
    empty_id = insert_report(archive, "NVDA", "nvda", saved_at)
    assert response_titles(archive, empty_id) == []

    def fail_read(**kwargs):
        raise RuntimeError("storage unavailable")

    monkeypatch.setattr(archive, "get_news_intel_by_query_id", fail_read)
    assert response_titles(archive, frozen_id) == ["Frozen Apple headline"]
    with pytest.raises(HTTPException) as error:
        response_titles(archive, empty_id)
    assert error.value.status_code == 500
