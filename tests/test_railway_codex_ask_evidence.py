import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests.litellm_stub import ensure_litellm_stub

ensure_litellm_stub()

from railway import codex_ask, patch_codex_news
from src.agent.agent_backend import AgentRunRequest


def test_ask_links_only_local_news_and_completed_web_open_url():
    opened_url = "https://publisher.example.com/News/Item?topic=stock&year=2026"
    unopened_url = "https://publisher.example.com/news/item?topic=stock&year=2026"
    local_url = "https://news.example.com/company-release"
    local_repo = SimpleNamespace(list_items=Mock(return_value=([SimpleNamespace(
        id=1, source_id=2, source_name="Local publisher", source_type="rss", title="Local item",
        summary="Local summary", url=local_url, source="Local publisher", published_at=None,
        fetched_at=None, scope_type="symbol", scope_value="AAPL", market="us",
    )], 1)))
    config = SimpleNamespace(tavily_api_keys=["unused-fixture"])
    intel = codex_ask.IntelligenceService(repository=local_repo, config=config)

    def generate(prompt, *_args, audit_context, **_kwargs):
        evidence = json.loads(prompt)["stock_evidence"][0]
        assert [evidence["quote"]["reference"], evidence["prior_report"]["reference"], evidence["news"][0]["reference"]] == ["Q1", "R1", "N1"]
        # Execute the exact collection hook inserted in the pinned Railway CLI runner.
        bindings = {"json": json}
        exec(patch_codex_news._CAPTURE_NEWS_URLS, bindings)
        events = [
            {"type": "item.completed", "item": {"type": "web_search", "action": {"type": "open_page", "url": opened_url}}},
            {"type": "item.completed", "item": {"type": "web_search", "action": {"type": "search", "url": unopened_url}}},
        ]
        bindings["_capture_codex_news_urls"]("\n".join(map(json.dumps, events)), audit_context["codex_news_observed_urls"])
        answer = (
            "Quote observation {{Q1}}. Prior report {{R1}}. Local release {{N1}}. Publisher {{W1}}. "
            "Unopened {{W2}} and made up {{Q99}}. Unsupported current price $499.00. "
            "The current price is $999 EUR at 23:59 CET {{Q1}}. Momentum remains weak. "
            f"[forged](<{unopened_url}>) ![pixel](https://tracker.example.com/b.gif) "
            "<https://elsewhere.example.com/fake> www.bad.example.com alice@example.com."
        )
        return SimpleNamespace(
            text=json.dumps({"answer": answer, "language": "en", "web_sources": [opened_url, unopened_url]}),
            usage={}, model="synthetic-model",
        )

    scope = SimpleNamespace(identities=[SimpleNamespace(stock_code="AAPL", asset_type="stock")])
    request = AgentRunRequest("", [], "What is the current price?", "synthetic", scope, 1, 5)
    with (
        patch.object(codex_ask, "DataFetcherManager"),
        patch.object(codex_ask, "IntelligenceService", return_value=intel),
        patch.object(codex_ask, "HistoryService"),
        patch.object(intel, "refresh_auto_sources", side_effect=AssertionError("Ask must use stored news")) as refresh,
        patch("src.search_service.get_search_service", side_effect=AssertionError("Ask must use Codex Web")) as search,
        patch.object(codex_ask, "_quote", return_value={
            "price": 101.25, "currency": "USD", "source": "synthetic quote provider",
            "quote_date": "2026-12-01", "fetched_at": "2026-12-02", "is_stale": True,
        }),
        patch.object(codex_ask, "_latest_report", return_value={"generated_at": "2026-11-20", "summary": "Historical view"}),
        patch.object(
            codex_ask, "_CodexAskCli", return_value=SimpleNamespace(generate=Mock(side_effect=generate)),
        ) as cli,
    ):
        result = codex_ask.CodexAskBackend(config).run(request)

    assert result.success and result.total_steps == 1
    search.assert_not_called()
    refresh.assert_not_called()
    local_repo.list_items.assert_called_once_with(
        scope_type="symbol", scope_value="AAPL", market="us", published_days=3, page=1, page_size=60,
    )
    assert 'web_search="live"' in cli.call_args.kwargs["preset"].argv
    assert f"[W1](<{opened_url.replace('&', '&amp;')}>)" in result.final_answer
    assert f"[N1](<{local_url}>)" in result.final_answer
    assert "Q1 — AAPL Quote observation · 101\\.25 USD · synthetic quote provider" in result.final_answer
    assert "R1 — AAPL Historical report" in result.final_answer
    assert "stale quote" in result.final_answer
    assert "source unverified" in result.final_answer
    assert "has not independently verified figures" in result.final_answer
    assert "Momentum remains weak" in result.final_answer
    assert "See the quote observation below" in result.final_answer
    assert "The figures in this statement could not be verified" in result.final_answer
    assert all(token not in result.final_answer for token in ["499", "999", "EUR", "23:59", "CET"])
    assert all(token not in result.final_answer for token in [unopened_url, "tracker.example.com", "elsewhere.example.com", "www.bad.example.com", "alice@example.com", "Q99"])


def test_ask_rejects_invalid_output_without_discarding_charged_usage():
    request = AgentRunRequest("", [], "Synthetic", "synthetic", None, 1, 5)
    usage = {"usage_available": True, "total_tokens": 12, "prompt_tokens": 10, "completion_tokens": 2}
    generated = SimpleNamespace(text="Unstructured answer", usage=usage, model="synthetic-model")
    with (
        patch.object(codex_ask, "_CodexAskCli", return_value=SimpleNamespace(generate=Mock(return_value=generated))),
        patch.object(codex_ask, "persist_llm_usage") as persist,
    ):
        result = codex_ask.CodexAskBackend(None).run(request)

    assert not result.success and result.error_code == "protocol_error" and not result.final_answer
    persist.assert_called_once_with(
        usage, "synthetic-model", call_type="agent", stock_code=None, attempt_kind="initial", backend="codex_cli",
    )


def test_long_prose_does_not_truncate_trusted_markdown_link():
    url = "https://www.publisher.example.com/company"
    output = json.dumps({"answer": "{{W1}} " + "A" * 5900, "language": "en", "web_sources": [url]})
    rendered = codex_ask._render_evidence_answer(output, [], {url})
    assert len(rendered) <= codex_ask._MAX_ANSWER_LENGTH
    assert rendered.endswith(f"[W1](<{url}>) — publisher\\.example\\.com")


def test_ask_uses_only_server_quote_values_and_hides_unverified_non_quote_amounts():
    opened_url = "https://publisher.example.com/company"
    quote = {
        "reference": "Q1", "price": 100, "currency": "USD", "source": "provider",
        "provider_timestamp": "2026-12-04T15:30:00Z",
    }
    evidence = [{"symbol": "AAPL", "quote": quote, "prior_report": None, "news": []}]
    output = json.dumps({
        "answer": (
            "The price is nine hundred ninety-nine euros at noon {{Q1}}. "
            "Momentum remains soft {{Q1}}. I see downside if demand cools. "
            "My forecast is $999 {{W1}}. Trading volume reportedly doubled {{W1}}."
        ),
        "language": "en",
        "web_sources": [opened_url],
    })
    rendered = codex_ask._render_evidence_answer(output, evidence, {opened_url})

    assert "Q1 — AAPL Quote observation · 100 USD" in rendered
    assert "2026\\-12\\-04T15\\:30\\:00Z" in rendered
    assert f"[W1](<{opened_url}>)" in rendered
    assert "Momentum remains soft" in rendered
    assert "I see downside if demand cools" in rendered
    assert "999" not in rendered and "ninety" not in rendered and "euros" not in rendered and "noon" not in rendered
    assert "doubled" not in rendered
    assert "The figures in this statement could not be verified" in rendered


def test_ask_hides_fullwidth_amounts_and_unsupported_currencies_without_removing_qualitative_analysis():
    output = json.dumps({
        "answer": "预期成长受需求拖累。现价９９９美元 {{Q9}}。目标价九百九十九美元，等待财报观察。",
        "language": "zh",
        "web_sources": [],
    })
    rendered = codex_ask._render_evidence_answer(output, [], set())
    assert "预期成长受需求拖累" in rendered
    assert "这句中的数字缺少可核实的证据" in rendered
    assert "９９９" not in rendered and "九百九十九" not in rendered and "Q9" not in rendered
