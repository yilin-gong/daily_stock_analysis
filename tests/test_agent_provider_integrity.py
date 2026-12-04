from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from tests.litellm_stub import ensure_litellm_stub

ensure_litellm_stub()

from src.agent.litellm_route_resolution import AgentLiteLLMRouteResolution
from src.agent.llm_adapter import LLMResponse, LLMToolAdapter, ToolCall
from src.agent.orchestrator import OrchestratorResult
from src.agent.protocols import AgentRunStats, StageResult
from src.agent.runner import run_agent_loop
from src.agent.tools.registry import ToolDefinition, ToolParameter, ToolRegistry
from src.llm.errors import call_litellm_with_param_recovery
from src.search_service import SearchResponse, SearchService, TavilySearchProvider, search_budget


def _adapter(models):
    adapter = LLMToolAdapter.__new__(LLMToolAdapter)
    adapter._config = SimpleNamespace(llm_model_list=[])
    adapter._backend_error = None
    adapter._route_resolution = AgentLiteLLMRouteResolution(True, models[0], models)
    return adapter


def test_parallel_legacy_agent_searches_share_one_fallback_with_nested_runs(monkeypatch):
    monkeypatch.delenv("DSA_CODEX_NEWS_ENABLED", raising=False)
    service = SearchService(tavily_keys=["synthetic"])
    # Represent a Codex-first service whose only available fallback is Tavily.
    service.prefers_codex_web = True
    fallback = Mock(side_effect=lambda query, **_: SearchResponse(query, [], "Tavily", success=False))
    monkeypatch.setattr(TavilySearchProvider, "search_once", fallback)
    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="search_topic",
        description="Search recent news about a topic",
        parameters=[ToolParameter(name="topic", type="string", description="Search topic")],
        handler=lambda topic: {"success": service.search_topic_news(topic).success},
    ))

    def run(topic):
        model = "openai/synthetic"
        adapter = SimpleNamespace(call_with_tools=Mock(side_effect=[
            LLMResponse(model=model, provider="openai", tool_calls=[
                ToolCall("first", "search_topic", {"topic": topic + " A"}),
                ToolCall("second", "search_topic", {"topic": topic + " B"}),
            ]),
            LLMResponse(model=model, provider="openai", content="No confirmed sources."),
        ]))
        result = run_agent_loop(messages=[{"role": "user", "content": "Review the news"}],
                                tool_registry=registry, llm_adapter=adapter, max_steps=2)
        assert result.success and len(result.tool_calls_log) == 2

    with search_budget():
        run("semiconductor")
        run("cloud services")
    assert fallback.call_count == 1
    run("earnings")
    assert fallback.call_count == 2


def test_fallback_replays_tool_pair_without_foreign_signatures():
    primary, fallback = "openai/synthetic-primary", "anthropic/synthetic-fallback"
    adapter = _adapter([primary, fallback])
    registry = ToolRegistry()
    registry.register(ToolDefinition("frozen_price", "One price", [], lambda: {"price": 101}))
    calls = []

    def completion(messages, _tools, model, **_kwargs):
        converted = adapter._convert_messages(messages, target_model=model)
        calls.append(converted)
        if len(calls) == 1:
            return LLMResponse(
                model=primary, provider="openai", reasoning_content="foreign reasoning",
                provider_blocks=[{"type": "thinking", "text": "foreign blocks"}],
                tool_calls=[ToolCall("frozen-quote", "frozen_price", {}, "foreign signature", {"remote": True})],
            )
        if model == primary:
            raise OSError("synthetic outage")
        assert [message["role"] for message in converted] == ["user", "assistant", "tool"]
        assert converted[-2]["tool_calls"][0] == {
            "id": converted[-1]["tool_call_id"],
            "type": "function", "function": {"name": "frozen_price", "arguments": "{}"},
        }
        assert converted[-2]["content"] is None and "reasoning_content" not in converted[-2]
        assert "101" in converted[-1]["content"]
        return LLMResponse(model=fallback, provider="anthropic", content="The observed price is 101.")

    with (
        patch("src.agent.llm_adapter.resolve_agent_litellm_route", return_value=adapter._route_resolution),
        patch.object(adapter, "_call_litellm_model", side_effect=completion),
    ):
        result = run_agent_loop(
            messages=[{"role": "user", "content": "Read the frozen quote."}],
            tool_registry=registry, llm_adapter=adapter, max_steps=2,
        )

    assert result.success and result.total_steps == 2
    assert len(calls) == 3
    assert calls[1][-2]["reasoning_content"] == "foreign reasoning"
    assert calls[1][-2]["tool_calls"][0]["provider_specific_fields"]["thought_signature"] == "foreign signature"


@pytest.mark.parametrize("first_end,expected_timeouts", [(0.033, [0.05, 0.017]), (0.051, [0.05])])
def test_parameter_retry_obeys_one_budget(first_end, expected_timeouts):
    clock = 0.0
    timeouts = []

    def sdk(kwargs):
        nonlocal clock
        timeout = kwargs["timeout"]
        timeouts.append(timeout)
        if "temperature" in kwargs:
            clock = first_end
            raise ValueError("temperature unsupported by offline fixture")
        clock += timeout
        raise TimeoutError("provider reached the remaining timeout")

    with (
        patch("src.llm.errors.monotonic", side_effect=lambda: clock),
        pytest.raises(TimeoutError),
    ):
        call_litellm_with_param_recovery(
            sdk, model="openai/synthetic", call_kwargs={"temperature": 0.2, "timeout": 0.05},
            deadline_monotonic=0.05, cache_recovery=False,
        )

    assert timeouts == pytest.approx(expected_timeouts)


def test_length_termination_neither_runs_incomplete_tool_nor_returns_partial_answer():
    model = "openai/synthetic"
    adapter = _adapter([model])
    registry = ToolRegistry()
    registry.register(ToolDefinition("frozen_price", "One price", [], lambda: pytest.fail("truncated tool must not run")))
    tool_call = SimpleNamespace(id="frozen-quote", function=SimpleNamespace(name="frozen_price", arguments="{"))
    partial = SimpleNamespace(choices=[SimpleNamespace(
        finish_reason="length", message=SimpleNamespace(content="Partial analysis", tool_calls=[tool_call]),
    )])
    parsed = adapter._parse_litellm_response(partial, model)

    with patch.object(adapter, "call_with_tools", return_value=parsed):
        result = run_agent_loop(messages=[{"role": "user", "content": "Synthetic"}],
                                tool_registry=registry, llm_adapter=adapter, max_steps=2)

    assert not result.success and not result.content and not result.tool_calls_log
    assert "输出长度限制" in result.error
    assert result.models_used == [model]


def test_model_count_uses_sdk_submissions_including_fallback_and_recovery():
    primary, fallback = "openai/synthetic-primary", "anthropic/synthetic-fallback"
    adapter = _adapter([primary, fallback])
    adapter._config.llm_temperature = 0.2
    adapter._router = None
    calls = []

    def completion(**kwargs):
        calls.append(kwargs["model"])
        if kwargs["model"] == primary:
            raise OSError("first route unavailable")
        if calls.count(fallback) == 1:
            raise ValueError("temperature unsupported")
        return SimpleNamespace(choices=[SimpleNamespace(
            finish_reason="stop", message=SimpleNamespace(content="Synthetic reply", tool_calls=[]),
        )])

    with (
        patch("src.agent.llm_adapter.resolve_agent_litellm_route", return_value=adapter._route_resolution),
        patch("src.agent.llm_adapter.get_api_keys_for_model", return_value=[]),
        patch("src.agent.llm_adapter.extra_litellm_params", return_value={}),
        patch("src.agent.llm_adapter.litellm.completion", side_effect=completion),
        patch("src.agent.runner._persist_usage"),
    ):
        result = run_agent_loop(
            messages=[{"role": "user", "content": "Synthetic"}], tool_registry=ToolRegistry(),
            llm_adapter=adapter, max_steps=1,
        )

    assert result.success and result.total_steps == 1
    assert calls == [primary, fallback, fallback]
    assert result.metrics["model_call_count"] == 3
    assert result.metrics["tool_call_count"] == 0
    assert result.metrics["wall_time_ms"] >= 0


def test_orchestrator_metric_does_not_sum_parallel_stage_durations_or_guess_missing_calls():
    stats = AgentRunStats()
    stats.record_stage(StageResult(stage_name="technical", duration_s=2, meta={"model_call_count": 1}))
    stats.record_stage(StageResult(stage_name="intel", duration_s=2, meta={"model_call_count": 3}))
    result = OrchestratorResult(stats=stats, total_steps=2, tool_calls_log=[{"name": "one-tool"}])

    assert result.execution_metrics(2050) == {
        "stage_count": 2, "model_call_count": 4, "tool_call_count": 1, "wall_time_ms": 2050,
    }
    stats.record_stage(StageResult(stage_name="custom", duration_s=1))
    assert result.execution_metrics(3020) == {"stage_count": 3, "tool_call_count": 1, "wall_time_ms": 3020}
