from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace

import httpx
import pytest

from src.services import tradytics_client as client

_NOW = datetime(2026, 12, 4, 23, 59, 29, tzinfo=timezone.utc)
_ESTIMATES = "/fundamentals/estimates"
_EARNINGS = "/fundamentals/earnings"
_FLOW = "/options/flow/timeline"
_PARAMS = {"symbol": "NBIS", "period": "quarter"}
_FLOW_PARAMS = {"symbol": "NVDA", "interval": "1d", "from": "2026-12-03", "to": "2026-12-03"}
_KEY = "tdy_isolated_test_key"


@pytest.fixture
def env(monkeypatch, tmp_path):
    clock = SimpleNamespace(now=_NOW)
    monkeypatch.setattr(client, "_now", lambda: clock.now)
    return clock, SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'test.sqlite3'}"), SimpleNamespace(tradytics_api_key=_KEY)


def _mock_http(monkeypatch, handler):
    seen = []

    def respond(request):
        seen.append(request)
        return handler(request)

    @contextmanager
    def stream(method, url, *, follow_redirects, **args):
        with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=follow_redirects) as http:
            with http.stream(method, url, **args) as response:
                yield response

    monkeypatch.setattr(client.httpx, "stream", stream)
    return seen


def _ok(stamp=_NOW, value=42):
    return httpx.Response(200, json={"data": [{"value": value}], "meta": {"as_of": stamp.isoformat()}})


def test_transport_is_same_origin_bearer_only_and_uses_warm_cache(monkeypatch, env, caplog):
    clock, db, config = env
    seen = _mock_http(monkeypatch, lambda _: _ok(_NOW - timedelta(minutes=5)))
    with caplog.at_level("INFO"):
        first = client.read_tradytics(_ESTIMATES, params=_PARAMS, db_manager=db, config=config)
        again = client.read_tradytics(_ESTIMATES, params={"period": "quarter", "symbol": "NBIS"}, db_manager=db, config=config)
    assert first.status == "fresh" and again.status == "cached" and first.data == again.data
    assert first.observed_at == again.observed_at == clock.now
    assert first.as_of == again.as_of == _NOW - timedelta(minutes=5)
    request, = seen
    assert request.method == "GET" and request.url.host == "tradytics.com"
    assert request.url.path == "/api/public/v1/fundamentals/estimates"
    assert request.headers["Authorization"] == f"Bearer {_KEY}"
    assert _KEY not in str(request.url) and _KEY not in caplog.text
    assert dict(request.url.params) == _PARAMS


def test_redirect_and_json_escaped_credential_never_leak(monkeypatch, env, caplog):
    clock, db, config = env
    target = "https://unrelated.invalid/"
    escaped_key = _KEY.replace("isolated", r"\u0069solated")
    responses = iter((httpx.Response(302, headers={"Location": target}),
                      httpx.Response(200, content=('{"data":[{"note":"' + escaped_key + '"}]}').encode())))
    seen = _mock_http(monkeypatch, lambda _: next(responses))
    with caplog.at_level("INFO"):
        redirected = client.read_tradytics(_ESTIMATES, params=_PARAMS, db_manager=db, config=config)
        reflected = client.read_tradytics(_ESTIMATES, params={**_PARAMS, "symbol": "AAPL"}, db_manager=db, config=config)
    assert redirected.data is None and redirected.reason == "provider_unavailable"
    assert reflected.data is None and reflected.reason == "invalid_provider_payload"
    assert len(seen) == 2 and all(request.url.host == "tradytics.com" for request in seen)
    assert _KEY not in caplog.text and _KEY not in repr(reflected)
    assert _KEY.encode() not in client._path(db).read_bytes()


@pytest.mark.parametrize(("endpoint", "params"), [
    ("https://unrelated.invalid/fundamentals/estimates", _PARAMS),
    ("/account/watchlists", {"symbol": "NBIS"}),
    (_ESTIMATES, {**_PARAMS, "apiKey": "unexpected"}),
    (_ESTIMATES, {**_PARAMS, "period": "annual"}),
    (_EARNINGS, {"symbol": "NBIS", "limit": True}),
    (_FLOW, {**_FLOW_PARAMS, "to": "2026-12-04"}),
])
def test_rejects_outside_request_scope_before_opening_quota_storage(monkeypatch, env, endpoint, params):
    _, db, config = env
    seen = _mock_http(monkeypatch, lambda _: pytest.fail("Unsupported query reached HTTP"))
    result = client.read_tradytics(endpoint, params=params, db_manager=db, config=config)
    assert result.reason == "unsupported_request" and not seen
    assert not client._path(db).exists()


def test_keep_earlier_observation_and_refuse_historical_refresh(monkeypatch, env):
    clock, db, config = env
    responses = iter((_ok(_NOW, 40), _ok(_NOW + timedelta(hours=7), 44)))
    seen = _mock_http(monkeypatch, lambda _: next(responses))
    assert client.read_tradytics(_ESTIMATES, params=_PARAMS, as_of=_NOW, db_manager=db, config=config).data is None
    first = client.read_tradytics(_ESTIMATES, params=_PARAMS, db_manager=db, config=config)
    clock.now += timedelta(hours=7)
    second = client.read_tradytics(_ESTIMATES, params=_PARAMS, db_manager=db, config=config)
    old = client.read_tradytics(_ESTIMATES, params=_PARAMS, as_of=_NOW + timedelta(minutes=1), db_manager=db, config=config)
    assert len(seen) == 2 and first.data != second.data
    assert old.data == first.data and old.as_of == first.as_of and old.observed_at == first.observed_at
    assert client.read_tradytics(_ESTIMATES, params=_PARAMS, as_of=_NOW - timedelta(seconds=1), db_manager=db).data is None


def test_transport_429_backoff_shared_and_stale_payload_keeps_its_time(monkeypatch, env):
    clock, db, config = env
    responses = iter((_ok(), httpx.Response(429, headers={"Retry-After": "2"}), _ok()))
    seen = _mock_http(monkeypatch, lambda _: next(responses))
    fresh = client.read_tradytics(_ESTIMATES, params=_PARAMS, db_manager=db, config=config)
    clock.now += timedelta(hours=7)
    stale = client.read_tradytics(_ESTIMATES, params=_PARAMS, db_manager=db, config=config)
    stopped = client.read_tradytics(_FLOW, params=_FLOW_PARAMS, db_manager=db, config=config)
    assert stale.status == "stale" and stale.reason == "provider_rate_limit"
    assert stale.data == fresh.data and stale.observed_at == fresh.observed_at and stale.as_of == fresh.as_of
    assert stopped.status == "quota" and stopped.reason == "provider_rate_limit" and len(seen) == 2
    clock.now += timedelta(seconds=3)
    assert client.read_tradytics(_FLOW, params=_FLOW_PARAMS, db_manager=db, config=config).status == "fresh"


def test_rolling_minute_shared_across_paths_and_utc_midnight(monkeypatch, env):
    clock, db, config = env
    seen = _mock_http(monkeypatch, lambda _: _ok())
    queries = [(_ESTIMATES, _PARAMS), (_FLOW, _FLOW_PARAMS), (_EARNINGS, {"symbol": "NBIS", "limit": 24}),
               ("/options/exposure", {"symbol": "NVDA", "greek": "gamma", "by": "strike", "date": "2026-12-03", "limit": 1})]
    for endpoint, params in queries:
        assert client.read_tradytics(endpoint, params=params, db_manager=db, config=config).status == "fresh"
    clock.now += timedelta(seconds=32)
    dark = {"symbol": "NVDA", "date": "2026-12-03", "window": 10, "limit": 6}
    result = client.read_tradytics("/darkpool/levels", params=dark, db_manager=db, config=config)
    assert result.status == "quota" and result.reason == "local_minute_limit" and len(seen) == 4
    clock.now += timedelta(seconds=30)
    assert client.read_tradytics("/darkpool/levels", params=dark, db_manager=db, config=config).status == "fresh"


def test_utc_day_budget_survives_new_manager_and_resets_at_midnight(monkeypatch, env):
    clock, db, config = env
    monkeypatch.setattr(client, "_DAY_LIMIT", 2)
    clock.now = _NOW - timedelta(minutes=5)
    seen = _mock_http(monkeypatch, lambda _: _ok(clock.now))
    for code in ("AAPL", "NVDA"):
        assert client.read_tradytics(_ESTIMATES, params={**_PARAMS, "symbol": code}, db_manager=db, config=config).status == "fresh"
        clock.now += timedelta(seconds=65)
    reopened = SimpleNamespace(_db_url=db._db_url)
    result = client.read_tradytics(_FLOW, params=_FLOW_PARAMS, db_manager=reopened, config=config)
    assert result.status == "quota" and result.reason == "local_day_limit" and len(seen) == 2
    clock.now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    assert client.read_tradytics(_FLOW, params=_FLOW_PARAMS, db_manager=reopened, config=config).status == "fresh"


def test_pending_same_query_coalescing_and_missing_quota_storage(monkeypatch, env):
    _, db, config = env
    started, release = Event(), Event()

    def hold(_):
        started.set()
        assert release.wait(3)
        return _ok()

    seen = _mock_http(monkeypatch, hold)
    with ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(client.read_tradytics, _ESTIMATES, params=_PARAMS, db_manager=db, config=config)
        try:
            assert started.wait(2)
            checked = client.read_tradytics(_ESTIMATES, params=_PARAMS, db_manager=db, config=config)
            assert checked.pending and checked.reason == "request_pending"
        finally:
            release.set()
        assert pending.result(timeout=2).status == "fresh"
    memory = SimpleNamespace(_db_url="sqlite:///:memory:")
    result = client.read_tradytics(_ESTIMATES, params=_PARAMS, db_manager=memory, config=config)
    assert result.reason == "quota_storage_unavailable" and len(seen) == 1


@pytest.mark.parametrize(("payload", "reason"), [
    ({"data": [], "meta": {"as_of": "2026-12-04"}}, "invalid_provider_timestamp"),
    ({"data": [], "meta": {"as_of": (_NOW + timedelta(seconds=1)).isoformat()}}, "future_provider_timestamp"),
])
def test_invalid_provider_time_has_no_cached_data(monkeypatch, env, payload, reason):
    _, db, config = env
    seen = _mock_http(monkeypatch, lambda _: httpx.Response(200, json=payload))
    first = client.read_tradytics(_ESTIMATES, params=_PARAMS, db_manager=db, config=config)
    second = client.read_tradytics(_ESTIMATES, params=_PARAMS, db_manager=db, config=config, refresh=False)
    assert first.reason == reason and second.reason == "no_cached_observation" and len(seen) == 1


def test_nonfinite_payload_is_null_and_oversized_payload_is_rejected(monkeypatch, env):
    _, db, config = env
    responses = iter((
        httpx.Response(200, content=b'{"data":[1e999,NaN,0.25]}'),
        httpx.Response(200, content=b'{"data":[' + b" " * client._MAX_BODY + b']}'),
    ))
    _mock_http(monkeypatch, lambda _: next(responses))
    good = client.read_tradytics(_ESTIMATES, params=_PARAMS, db_manager=db, config=config)
    too_large = client.read_tradytics(_ESTIMATES, params={**_PARAMS, "symbol": "NVDA"}, db_manager=db, config=config)
    assert good.data == {"data": [None, None, 0.25]}
    assert too_large.data is None and too_large.reason == "invalid_provider_payload"
