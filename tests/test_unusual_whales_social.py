"""Verify public account identity, publication boundaries, and short ticker-scoped excerpts."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from src.services import unusual_whales_social as social

NOW = datetime(2026, 12, 6, 19, tzinfo=timezone.utc)
POST_ID = "2129640046802473389"


def _row(post_id=POST_ID, *, stamp=NOW - timedelta(minutes=2), **changes):
    return {
        "type": "status", "provider": "twitter", "id": post_id,
        "url": f"https://twitter.com/unusual_whales/status/{post_id}?s=20",
        "text": "NVIDIA shares mentioned in a public update; $MSFT. Read details https://example.org/$AMZN",
        "created_at": stamp.strftime("%a %b %d %H:%M:%S %z %Y"), "created_timestamp": int(stamp.timestamp()),
        "author": {"id": "1200616796295847936", "screen_name": "unusual_whales", "protected": False},
        "reposted_by": None, "replying_to": None,
        "quote": {"text": "This is a quoted author, not the source: $GOOG"},
        **changes,
    }


def _stub(monkeypatch, *rows):
    limits = []

    def download(limit):
        limits.append(limit)
        return {"code": 200, "results": list(rows)}

    monkeypatch.setattr(social, "_download", download)
    return limits


def test_timeline_maps_exact_ticker_and_distinctive_issuer_only_from_own_excerpt(monkeypatch):
    limits = _stub(monkeypatch, _row())
    post, = social.fetch_unusual_whales_posts(limit=999, now=NOW)
    assert post.url == f"https://x.com/unusual_whales/status/{POST_ID}"
    assert post.published_at == NOW - timedelta(minutes=2)
    assert post.symbols == ("MSFT", "NVDA")
    assert post.summary == "" and "example.org" not in post.title
    assert limits == [50]


def test_no_identity_from_generic_words_other_authors_or_market_headlines(monkeypatch):
    _stub(monkeypatch, _row(text="Apple prices and Alphabet trivia in an unrelated market overview."))
    post, = social.fetch_unusual_whales_posts(now=NOW)
    assert post.symbols == ()

    correct = _row()["author"]
    _stub(monkeypatch,
          _row(author={**correct, "id": "1234"}),
          _row(author={**correct, "screen_name": "unusual_whale"}),
          _row(author={**correct, "protected": True}),
          _row(reposted_by={"id": "1234"}),
          _row(replying_to="other_account"),
          _row(url=f"https://x.com/other/status/{POST_ID}"),
          _row(url=f"https://unusual_whales@x.com/unusual_whales/status/{POST_ID}"),
          _row(url=f"https://x.com.evil.test/unusual_whales/status/{POST_ID}"),
          _row(provider="bluesky"),
          _row(type="tombstone"))
    assert social.fetch_unusual_whales_posts(now=NOW) == ()


def test_future_differing_and_old_times_are_excluded_without_rewriting_dates(monkeypatch):
    _stub(monkeypatch,
          _row(stamp=NOW + timedelta(seconds=1)),
          _row(created_at="2026-12-06T16:03:45-05:00"),
          _row(created_at="2026-12-06T18:58:00"),
          _row(stamp=NOW - timedelta(days=7, seconds=1)),
          _row(created_timestamp=True),
          _row(created_timestamp=10**500))
    assert social.fetch_unusual_whales_posts(now=NOW) == ()
    _stub(monkeypatch, _row(created_at="2026-12-06T13:58:00-05:00"))
    assert social.fetch_unusual_whales_posts(now=NOW)[0].published_at.isoformat() == "2026-12-06T18:58:00+00:00"


def test_caps_plain_text_and_removes_tracking_resources_but_keeps_market_posts(monkeypatch):
    second = "2129637243593584683"
    third = "2129622144283758915"
    _stub(monkeypatch,
          _row(second, text="<b>NVIDIA</b> public update \u202e " + "details " * 1000),
          _row(third, stamp=NOW - timedelta(minutes=1), text="General information about U.S. equities."),
          _row(second, text="<b>NVIDIA</b> public update \u202e " + "details " * 1000))
    newest, featured = social.fetch_unusual_whales_posts(now=NOW)
    assert newest.symbols == () and newest.post_id == third
    assert len(featured.title) <= 180 and len(featured.title.split()) <= 24 and featured.title.endswith("…")
    assert "<b>" not in featured.title and "\u202e" not in featured.title and featured.symbols == ("NVDA",)

    _stub(monkeypatch, _row(second), _row(second, text="Conflicting report for the same post ID"))
    assert social.fetch_unusual_whales_posts(now=NOW) == ()


def test_provider_errors_do_not_become_false_empty_success_or_retry(monkeypatch):
    with pytest.raises(social.UnusualWhalesSocialError):
        social.fetch_unusual_whales_posts(limit=True, now=NOW)
    with pytest.raises(social.UnusualWhalesSocialError):
        social.fetch_unusual_whales_posts(now=NOW.replace(tzinfo=None))
    monkeypatch.setattr(social, "_download", lambda limit: {"code": 429, "results": []})
    with pytest.raises(social.UnusualWhalesSocialError, match="Invalid"):
        social.fetch_unusual_whales_posts(now=NOW)


def test_fixed_public_transport_is_keyless_no_redirect_and_bounds_response(monkeypatch):
    requests = []

    class Reply:
        status_code = 200

        def iter_bytes(self, *, chunk_size):
            assert chunk_size == 16_384
            return iter([b"x" * (social._MAX_RESPONSE + 1)])

    @contextmanager
    def stream(method, url, **kwargs):
        requests.append((method, url, kwargs))
        yield Reply()

    monkeypatch.setattr(social.httpx, "stream", stream)
    with pytest.raises(social.UnusualWhalesSocialError, match="read limit"):
        social.fetch_unusual_whales_posts(limit=12, now=NOW)
    request, = requests
    assert request[:2] == ("GET", "https://api.fxtwitter.com/2/profile/unusual_whales/statuses")
    assert request[2]["params"] == {"count": 12}
    assert request[2]["follow_redirects"] is False
    assert "Authorization" not in request[2]["headers"] and "Cookie" not in request[2]["headers"]


def _stream_responses(monkeypatch, *responses):
    calls = []
    expected = iter(responses)

    @contextmanager
    def stream(method, url, **kwargs):
        calls.append((method, url, kwargs["params"]))
        candidate = next(expected)
        if isinstance(candidate, Exception):
            raise candidate
        yield candidate

    monkeypatch.setattr(social.httpx, "stream", stream)
    monkeypatch.setattr(social, "sleep", lambda duration: None)
    return calls


@pytest.mark.parametrize("first", [httpx.Response(404), httpx.Response(200, json={"code": 503}), httpx.ConnectError("fixture")])
def test_same_documented_timeline_retries_once_after_transient_failure(monkeypatch, first):
    success = httpx.Response(200, json={"code": 200, "results": [_row()]})
    calls = _stream_responses(monkeypatch, first, success)
    assert social.fetch_unusual_whales_posts(limit=50, now=NOW)[0].symbols == ("MSFT", "NVDA")
    request = ("GET", social.UNUSUAL_WHALES_TIMELINE_URL, {"count": 50})
    assert calls == [request, request]


@pytest.mark.parametrize("status, delay", [(401, None), (403, None), (429, "120"), (503, "30")])
def test_auth_rate_limit_and_explicit_backoffs_do_not_make_another_request(monkeypatch, status, delay):
    headers = {"Retry-After": delay} if delay else {}
    calls = _stream_responses(monkeypatch, httpx.Response(status, headers=headers, content=b"provider body"))
    with pytest.raises(social.UnusualWhalesSocialError) as caught:
        social.fetch_unusual_whales_posts(now=NOW)
    assert caught.value.status_code == status and caught.value.reason == "http_status"
    assert caught.value.retry_after_seconds == (int(delay) if delay else None)
    assert "provider body" not in str(caught.value) and len(calls) == 1


def test_retry_exhaustion_and_http_date_backoff_are_bounded(monkeypatch):
    calls = _stream_responses(monkeypatch, httpx.Response(404), httpx.Response(502))
    with pytest.raises(social.UnusualWhalesSocialError) as caught:
        social.fetch_unusual_whales_posts(now=NOW)
    assert caught.value.status_code == 502 and len(calls) == 2
    assert social._retry_after("Sun, 06 Dec 2026 19:02:00 GMT", NOW) == 120
    assert social._retry_after("86400", NOW) == 86400
    assert social._retry_after("10000000", NOW) == 9_999_999
    assert social._retry_after("invalid", NOW) is None


def test_json_rate_limit_preserves_retry_header_without_repeating(monkeypatch):
    response = httpx.Response(200, headers={"Retry-After": "900"}, json={"code": 429})
    calls = _stream_responses(monkeypatch, response)
    with pytest.raises(social.UnusualWhalesSocialError) as caught:
        social.fetch_unusual_whales_posts(now=NOW)
    assert caught.value.status_code == 429 and caught.value.retry_after_seconds == 900 and len(calls) == 1
