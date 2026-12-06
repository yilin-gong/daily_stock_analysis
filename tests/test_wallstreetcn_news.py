from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json

import pytest

from src.services import wallstreetcn_news as news


NOW = datetime(2026, 12, 6, 18, tzinfo=timezone.utc)


def row(item_id, **fields):
    return {"id": item_id, "type": "live", "is_priced": False, "title": "Market headline",
            "content": "Body may contain gated material", "content_text": "Body must stay out of storage",
            "content_more": "Extended member-only content", "article": {"content": "Nested article body"},
            "uri": f"https://wallstreetcn.com/livenews/{item_id}", "display_time": int(NOW.timestamp()) - item_id,
            "channels": ["us-stock-channel", "global-channel"], **fields}


def envelope(*rows):
    return {"code": 20000, "message": "OK", "data": {"items": list(rows), "polling_cursor": "ignored"}}


def test_exact_publisher_channels_single_page_and_no_body(monkeypatch):
    calls = []

    @contextmanager
    def stream(method, url, *, params, headers, timeout, follow_redirects):
        calls.append((method, url, params))
        assert timeout == 4 and not follow_redirects and headers["Accept"] == "application/json"
        assert "Authorization" not in headers and "Cookie" not in headers
        yield FakeResponse(json.dumps(envelope(row(1))).encode())

    monkeypatch.setattr(news.httpx, "stream", stream)
    first, = news.fetch_wallstreetcn_news("us-stock", limit=2, now=NOW)
    second, = news.fetch_wallstreetcn_news("global", limit=100, now=NOW)
    assert calls == [("GET", news._API, {"channel": "us-stock-channel", "client": "pc", "limit": 2}),
                     ("GET", news._API, {"channel": "global-channel", "client": "pc", "limit": 20})]
    assert first.item_id == second.item_id == 1 and first.url == second.url
    assert (first.channel, second.channel) == ("us-stock", "global")
    assert first.published_at == NOW - timedelta(seconds=1) and first.published_at.tzinfo is timezone.utc
    assert first.summary == second.summary == "" and first.title == "Market headline"
    assert "Nested article" not in repr(first) and "Extended member" not in repr(first)


def test_filters_member_content_invalid_identity_time_and_duplicate_ids(monkeypatch):
    data = envelope(
        row(21, channels=["global-channel"]), row(20, is_priced=True), row(19, is_priced=None),
        row(18, title="Member item", is_vip=True), row(17, type="article"),
        row(16, uri="https://wallstreetcn.com.evil.example/livenews/16"),
        row(15, uri="https://wallstreetcn.com/livenews/14"),
        row(14, uri="https://wallstreetcn.com@other.example/livenews/14"),
        row(13, display_time=int(NOW.timestamp()) + 1), row(12, display_time=True), row(11, display_time=10**20),
        row(10, title="", highlight_title=""), row(9, title="", highlight_title="Disclosed headline"),
        row(8, title="<b>Current</b> &amp; verified", uri="https://wallstreetcn.com/livenews/8?client=foo#anchor"),
        row(8, title="Older duplicate", display_time=int(NOW.timestamp()) - 80),
    )
    monkeypatch.setattr(news, "_download", lambda *args, **kwargs: data)
    items = news.fetch_wallstreetcn_news("us-stock", limit=10, now=NOW)
    assert [(item.item_id, item.title, item.url) for item in items] == [
        (8, "Current & verified", "https://wallstreetcn.com/livenews/8"),
        (9, "Disclosed headline", "https://wallstreetcn.com/livenews/9"),
    ]


def test_empty_success_is_distinct_from_error_and_input_checked_before_network(monkeypatch):
    monkeypatch.setattr(news, "_download", lambda *args, **kwargs: envelope())
    assert news.fetch_wallstreetcn_news("global", now=NOW) == ()
    with pytest.raises(news.WallstreetCNNewsError, match="channel or limit"):
        news.fetch_wallstreetcn_news("https://api-one-wscn.awtmt.com/")
    with pytest.raises(news.WallstreetCNNewsError, match="channel or limit"):
        news.fetch_wallstreetcn_news("global", limit=True)
    with pytest.raises(news.WallstreetCNNewsError, match="timezone"):
        news.fetch_wallstreetcn_news("global", now=NOW.replace(tzinfo=None))
    monkeypatch.setattr(news, "_download", lambda *args, **kwargs: {"code": 403, "message": "provider text", "data": {"items": []}})
    with pytest.raises(news.WallstreetCNNewsError, match="Invalid WallstreetCN public feed"):
        news.fetch_wallstreetcn_news("global", now=NOW)


class FakeResponse:
    def __init__(self, contents, *, status_code=200, headers=None):
        self.contents = contents
        self.status_code = status_code
        self.headers = headers or {}

    def iter_bytes(self, *, chunk_size):
        for index in range(0, len(self.contents), chunk_size):
            yield self.contents[index:index + chunk_size]


@pytest.mark.parametrize("response,expected", [
    (FakeResponse(b"login required", status_code=403), "unavailable"),
    (FakeResponse(b"redirect", status_code=301), "unavailable"),
    (FakeResponse(b"", headers={"Content-Length": str(news._MAX_BODY + 1)}), "size limit"),
    (FakeResponse(b"x" * (news._MAX_BODY + 1)), "read limit"),
    (FakeResponse(b"<html>error</html>"), "Invalid WallstreetCN public feed"),
])
def test_failures_never_fallback_to_credentials_or_return_protected_text(monkeypatch, response, expected):
    @contextmanager
    def stream(*args, **kwargs):
        yield response

    monkeypatch.setattr(news.httpx, "stream", stream)
    with pytest.raises(news.WallstreetCNNewsError, match=expected):
        news.fetch_wallstreetcn_news("global", now=NOW)


@pytest.mark.parametrize("failure", [news.httpx.ReadTimeout("request internals"), FakeResponse(b"proxy fault", status_code=503)])
def test_transient_failure_recovers_once_on_same_host_with_smaller_page(monkeypatch, failure):
    calls = []

    @contextmanager
    def stream(method, url, *, params, timeout, **kwargs):
        calls.append((method, url, params["channel"], params["limit"], timeout))
        if len(calls) == 1:
            if isinstance(failure, Exception):
                raise failure
            yield failure
        else:
            yield FakeResponse(json.dumps(envelope(row(1))).encode())

    monkeypatch.setattr(news.httpx, "stream", stream)
    items = news.fetch_wallstreetcn_news("global", limit=50, now=NOW)
    assert [item.item_id for item in items] == [1]
    assert calls == [("GET", news._API, "global-channel", 20, 4.0), ("GET", news._API, "global-channel", 12, 2.5)]


@pytest.mark.parametrize("status,reason,retry_after", [(401, "restricted", None), (403, "restricted", None),
                                                       (429, "rate_limited", "900"), (503, "http_error", "120")])
def test_access_and_cooldown_statuses_do_not_retry_or_surface_raw_body(monkeypatch, status, reason, retry_after):
    calls = []

    @contextmanager
    def stream(*args, **kwargs):
        calls.append(1)
        yield FakeResponse(b"untrusted body or credentials", status_code=status,
                           headers={"Retry-After": retry_after} if retry_after else {})

    monkeypatch.setattr(news.httpx, "stream", stream)
    with pytest.raises(news.WallstreetCNNewsError) as error:
        news.fetch_wallstreetcn_news("global", now=NOW)
    assert len(calls) == 1 and "untrusted" not in str(error.value)
    assert (error.value.status_code, error.value.reason, error.value.retry_after_seconds) == (
        status, reason, None if retry_after is None else int(retry_after),
    )
