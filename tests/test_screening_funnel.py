"""Saved screening selections use exact candidates, atomic edits and the existing analysis queue."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.deps import get_config_dep, get_database_manager, get_system_config_service
from api.v1.endpoints import screening
from api.v1.endpoints.stocks import remove_from_watchlist
from api.v1.schemas.history import WatchlistRequest
from src.config import Config
from src.core.config_manager import ConfigManager
from src.services.screening_funnel_service import promote_selected_stocks, queue_selected_stocks
from src.services.system_config_service import SystemConfigService
from src.storage import DatabaseManager

PREFIX = '/api/v1/screening/runs'


@pytest.fixture
def screening_http(tmp_path, monkeypatch):
    path = tmp_path / '.env'
    path.write_text('STOCK_LIST=MSFT,brk-b,600519\n', encoding='utf-8')
    monkeypatch.setenv('ENV_FILE', str(path))
    monkeypatch.setenv('DATABASE_PATH', str(tmp_path / 'screening.sqlite'))
    monkeypatch.setenv('STOCK_LIST', 'MSFT,brk-b,600519')
    Config.reset_instance()
    DatabaseManager.reset_instance()
    try:
        db = DatabaseManager.get_instance()
        for run_id, market, codes in (
            ('retained-us', 'us', ['AAPL', 'BRK.B', 'SPX', 'MSFT', 'NVDA']),
            ('another-us', 'us', ['META']), ('retained-cn', 'cn', ['600519']),
        ):
            assert db.save_screening_run({
                'run_id': run_id, 'strategy': 'synthetic', 'market': market,
                'candidate_count': len(codes), 'candidates': [{'code': code} for code in codes],
            })
        service = SystemConfigService(manager=ConfigManager(env_path=path))
        config = Config(screening_enabled=True)
        app = FastAPI()
        app.include_router(screening.router, prefix='/api/v1/screening')
        app.dependency_overrides.update({
            get_config_dep: lambda: config, get_database_manager: lambda: db, get_system_config_service: lambda: service,
        })
        queue = Mock()
        monkeypatch.setattr(screening, 'get_task_queue', lambda: queue)
        with TestClient(app) as client:
            yield client, service, queue, config
    finally:
        Config.reset_instance()
        DatabaseManager.reset_instance()


def _items(response):
    assert response.status_code == 200, response.text
    assert response.json()['run_id'] == 'retained-us'
    return [(item['code'], item['status'], item['task_id']) for item in response.json()['items']]


def test_promote_appends_only_selected_run_members_and_is_idempotent(screening_http):
    client, service, queue, _ = screening_http
    endpoint = f'{PREFIX}/retained-us/promote-watchlist'
    response = client.post(endpoint, json={'stock_codes': ['aapl.us', 'BRK-B', 'BRK.B', 'META', 'SPX']})
    assert _items(response) == [
        ('AAPL', 'added', None), ('BRK.B', 'already_present', None), ('BRK.B', 'duplicate_selection', None),
        ('META', 'not_in_run', None), ('SPX', 'unsupported_symbol', None),
    ]
    codes, version = service.get_watchlist_snapshot()
    assert codes == ['MSFT', 'brk-b', '600519', 'AAPL']
    assert _items(client.post(endpoint, json={'stock_codes': ['AAPL']})) == [('AAPL', 'already_present', None)]
    assert service.get_watchlist_snapshot() == (codes, version)
    queue.submit_tasks_batch.assert_not_called()


def test_analysis_reuses_queue_and_reports_duplicates_without_changing_watchlist(screening_http):
    client, service, queue, _ = screening_http
    before = service.get_watchlist_snapshot()
    queue.submit_tasks_batch.return_value = (
        [SimpleNamespace(stock_code='NVDA', task_id='queued-task')],
        [SimpleNamespace(stock_code='MSFT', existing_task_id='running-task')],
    )
    response = client.post(f'{PREFIX}/retained-us/analyze-selected', json={'stock_codes': ['MSFT', 'NVDA', 'META']})
    assert _items(response) == [
        ('MSFT', 'already_running', 'running-task'), ('NVDA', 'queued', 'queued-task'), ('META', 'not_in_run', None),
    ]
    queue.submit_tasks_batch.assert_called_once_with(stock_codes=['MSFT', 'NVDA'], report_type='detailed', selection_source='import', notify=False)
    assert service.get_watchlist_snapshot() == before


def test_selection_rejects_missing_disabled_and_non_us_runs_without_side_effects(screening_http):
    client, service, queue, config = screening_http
    before = service.get_watchlist_snapshot()
    for run_id, expected in [('old-deleted', 404), ('retained-cn', 400)]:
        response = client.post(f'{PREFIX}/{run_id}/analyze-selected', json={'stock_codes': ['NVDA']})
        assert response.status_code == expected
    assert client.post(f'{PREFIX}/retained-us/analyze-selected', json={'stock_codes': ['NVDA'] * 101}).status_code == 422
    config.screening_enabled = False
    assert client.post(f'{PREFIX}/retained-us/promote-watchlist', json={'stock_codes': ['NVDA']}).status_code == 403
    assert service.get_watchlist_snapshot() == before
    queue.submit_tasks_batch.assert_not_called()


def test_queue_failure_retains_successful_chunk_and_reports_remaining_codes():
    codes = [f'AA{chr(65 + index // 26)}{chr(65 + index % 26)}' for index in range(55)]
    queue = Mock()

    def submit(stock_codes, **_):
        if len(stock_codes) < 50:
            raise RuntimeError('Queue temporarily unavailable')
        return [SimpleNamespace(stock_code=code, task_id=code) for code in stock_codes], []

    queue.submit_tasks_batch.side_effect = submit
    result = queue_selected_stocks(codes, queue)
    assert [result[code]['status'] for code in codes] == ['queued'] * 50 + ['not_submitted'] * 5


def test_concurrent_promotions_and_manual_remove_keep_independent_changes(screening_http, monkeypatch):
    _, service, _, _ = screening_http
    managers = [SystemConfigService(manager=ConfigManager(env_path=service._manager.env_path)) for _ in range(3)]
    barrier = Barrier(3, timeout=5)
    for manager in managers:
        original = manager.get_watchlist_snapshot
        def snapshot(original=original, first=[True]):
            value = original()
            if first[0]:
                first[0] = False
                barrier.wait()
            return value
        monkeypatch.setattr(manager, 'get_watchlist_snapshot', snapshot)

    with ThreadPoolExecutor(max_workers=3) as executor:
        operations = [
            executor.submit(promote_selected_stocks, ['AAPL'], managers[0]),
            executor.submit(promote_selected_stocks, ['NVDA'], managers[1]),
            executor.submit(remove_from_watchlist, WatchlistRequest(stock_code='MSFT'), managers[2]),
        ]
        for operation in operations:
            operation.result(timeout=10)

    assert set(service.get_watchlist_snapshot()[0]) == {'brk-b', '600519', 'AAPL', 'NVDA'}
