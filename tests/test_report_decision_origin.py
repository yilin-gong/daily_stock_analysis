"""Report producers distinguish model decisions from fallback report fields."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.agent.agents.decision_agent import DecisionAgent
from src.agent.executor import AgentResult
from src.agent.orchestrator import AgentOrchestrator
from src.agent.protocols import AgentOpinion, StageResult, StageStatus
from src.agent.tools.registry import ToolRegistry
from src.analyzer import (
    GeminiAnalyzer,
    known_report_position,
    stabilize_decision_with_structure,
)
from src.core.pipeline import StockAnalysisPipeline
from src.enums import ReportType


def _analyzer(language="zh"):
    analyzer = GeminiAnalyzer.__new__(GeminiAnalyzer)
    analyzer._config_override = SimpleNamespace(report_language=language)
    return analyzer


def _parse(payload, *, portfolio_context=None):
    return _analyzer()._parse_response(
        json.dumps(payload), "AAPL", "Apple", has_position=known_report_position(portfolio_context, "AAPL"),
    )


def _write_signal(pipeline, result):
    with patch("src.core.pipeline.extract_and_persist_from_analysis_result") as writer:
        pipeline._extract_decision_signal_after_history_save(
            result=result, query_id="fixture-query", source_report_id=1, report_type="detailed", context_snapshot={},
        )
    return writer


@pytest.mark.parametrize(("trend", "source"), [(None, "unavailable"), ("—", "unavailable"), ("震荡", "model")])
def test_model_trend_provenance_distinguishes_a_missing_direction_from_sideways(trend, source):
    result = _parse({"trend_prediction": trend, "analysis_summary": "Preliminary context"})

    assert result.success
    assert result.trend_prediction == "震荡"
    assert result.to_dict()["trend_prediction_source"] == source


@pytest.mark.parametrize("model_fields", [{}, {"action": {"placeholder": "watch"}}, {"operation_advice": "待补充"}])
def test_partial_report_cannot_publish_an_action_inferred_from_fallback_fields(model_fields):
    result = _parse({"analysis_summary": "Only preliminary context.", "sentiment_score": 88, **model_fields})
    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    original_advice = result.operation_advice

    # An ambiguous neutral default must not be rewritten into Watch by the price/flow guardrail.
    stabilize_decision_with_structure(result, {
        "current_price": 105, "support_levels": [100], "resistance_levels": [120],
    }, {"capital_flow": {"stock_flow": {"main_net_inflow": 0}}})
    assert result.operation_advice == original_advice
    pipeline._refresh_decision_action_for_final_result(
        result, report_type="detailed", previous_operation_advice=original_advice,
    )

    assert result.success
    assert result.action is None and result.action_label is None
    assert result.to_dict()["decision_action_source"] == "missing"
    assert result.to_dict()["decision_initial_action"] is None
    assert "operation_advice" in _analyzer()._check_content_integrity(result)[1]
    _write_signal(pipeline, result).assert_not_called()


def test_explicit_watch_is_kept_and_guardrail_has_separate_initial_action():
    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    explicit_watch = _parse({"action": "watch", "analysis_summary": "Wait for confirmation.", "sentiment_score": 50})
    assert explicit_watch.action == explicit_watch.decision_initial_action == "watch"
    assert explicit_watch.decision_action_source == "model_action"
    _write_signal(pipeline, explicit_watch).assert_called_once()

    buy = _parse({"action": "buy", "operation_advice": "买入", "decision_type": "buy", "sentiment_score": 75})
    previous_advice = buy.operation_advice
    stabilize_decision_with_structure(buy, fundamental_context={"capital_flow": {"status": "not_supported"}})
    pipeline._refresh_decision_action_for_final_result(
        buy, report_type="detailed", previous_operation_advice=previous_advice,
    )
    assert buy.action == "hold" and buy.decision_initial_action == "buy"
    assert buy.dashboard["decision_score_calibration"]["guardrail_reason"]


@pytest.mark.parametrize("portfolio_context,action", [
    ({"symbol": "AAPL.US", "quantity": 3}, "reduce"),
    ({"symbol": "AAPL", "quantity": 0}, "watch"),
    ({"symbol": "MSFT", "quantity": 3}, None),
    ({"symbol": "AAPL", "quantity": float("nan")}, None),
    (None, None),
])
def test_only_the_known_position_branch_can_supply_missing_generic_action(portfolio_context, action):
    payload = {"analysis_summary": "Position-specific report", "dashboard": {"core_conclusion": {"position_advice": {
        "has_position": "减仓", "no_position": "观望",
    }}}}
    result = _parse(payload, portfolio_context=portfolio_context)
    assert result.action == result.decision_initial_action == action
    assert result.decision_action_source == ("position_advice" if action else "missing")
    assert result.dashboard == payload["dashboard"]
    if action == "reduce":
        assert result.decision_type == "sell"


def test_holding_context_does_not_overwrite_generic_model_action():
    result = _parse({"operation_advice": "观望", "sentiment_score": 50, "dashboard": {"core_conclusion": {
        "position_advice": {"has_position": "减仓", "no_position": "观望"},
    }}}, portfolio_context={"symbol": "AAPL", "quantity": 3})
    assert result.action == "watch" and result.decision_action_source == "model_advice"
    assert result.get_position_advice(has_position=True) == "减仓"


def test_agent_default_and_invalid_cli_text_are_not_actual_decisions():
    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    pipeline.config = SimpleNamespace(report_language="zh")
    partial = pipeline._agent_result_to_analysis_result(
        AgentResult(success=True, dashboard={"analysis_summary": "Partial findings."}),
        "AAPL", "Apple", ReportType.FULL, "fixture-query",
    )
    assert partial.success and partial.decision_action_source == "missing"
    assert partial.action is None
    assert partial.to_dict()["trend_prediction_source"] == "unavailable"
    _write_signal(pipeline, partial).assert_not_called()

    invalid = _analyzer()._parse_response("bullish buy breakthrough", "AAPL", "Apple")
    assert not invalid.success and invalid.decision_action_source == "failed"
    assert invalid.action is None
    assert invalid.to_dict()["trend_prediction_source"] == "unavailable"
    _write_signal(pipeline, invalid).assert_not_called()


def test_agent_position_branch_uses_the_same_known_portfolio_context():
    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    pipeline.config = SimpleNamespace(report_language="zh")
    output = AgentResult(success=True, dashboard={"operation_advice": {
        "has_position": "减仓", "no_position": "观望",
    }})
    result = pipeline._agent_result_to_analysis_result(
        output, "AAPL", "Apple", ReportType.FULL, "fixture-query",
        portfolio_context={"symbol": "AAPL", "quantity": 2},
    )

    assert result.action == result.decision_initial_action == "reduce"
    assert result.decision_type == "sell" and result.decision_action_source == "position_advice"


def test_portfolio_prompt_explicitly_chooses_only_the_known_branch():
    analyzer = _analyzer("en")
    with patch.object(analyzer, "_get_skill_prompt_sections", return_value=(None, None, False)):
        held = analyzer._format_prompt({"code": "AAPL", "portfolio_context": {"symbol": "AAPL", "quantity": 1}},
                                       "Apple", report_language="en")
        empty = analyzer._format_prompt({"code": "AAPL", "portfolio_context": {"symbol": "AAPL", "quantity": 0}},
                                        "Apple", report_language="en")
        unknown = analyzer._format_prompt({"code": "AAPL"}, "Apple", report_language="en")

    assert "Use `position_advice.has_position` for this portfolio report" in held
    assert "Use `position_advice.no_position` for this portfolio report" in empty
    assert "for this portfolio report" not in unknown


def _graph_report(payload, *, risk=False, portfolio_context=None, technical=None):
    tools = ToolRegistry()
    adapter = SimpleNamespace()
    decision = DecisionAgent(tool_registry=tools, llm_adapter=adapter)
    orchestrator = AgentOrchestrator(
        tool_registry=tools, llm_adapter=adapter, mode="quick", config=SimpleNamespace(agent_risk_override=True),
    )

    def decision_stage(ctx, **_):
        raw_text = json.dumps(payload)
        opinion = decision.post_process(ctx, raw_text)
        if opinion is not None:
            ctx.add_opinion(opinion)
        return StageResult(stage_name="decision", status=StageStatus.COMPLETED, opinion=opinion,
                           meta={"raw_text": raw_text, "models_used": ["requested/model"]})

    def technical_stage(ctx, **_):
        opinion = AgentOpinion(agent_name="technical", signal="hold", raw_data=technical)
        ctx.add_opinion(opinion)
        return StageResult(stage_name="technical", status=StageStatus.COMPLETED, opinion=opinion)

    def risk_stage(ctx, **_):
        ctx.add_risk_flag("insider", "Observed synthetic risk event", severity="high")
        ctx.add_opinion(AgentOpinion(agent_name="risk", signal="sell", confidence=0.9,
                                     raw_data={"veto_buy": True, "reasoning": "Verified risk event"}))
        return StageResult(stage_name="risk", status=StageStatus.COMPLETED)

    agents = [SimpleNamespace(agent_name="decision", run=decision_stage)]
    if risk:
        agents.insert(0, SimpleNamespace(agent_name="risk", run=risk_stage))
    if technical is not None:
        agents.insert(0, SimpleNamespace(agent_name="technical", run=technical_stage))
    with patch.object(orchestrator, "_build_agent_chain", return_value=agents):
        graph = orchestrator.run("Analyse AAPL", {
            "stock_code": "AAPL", "trend_result": {"current_price": 105}, "portfolio_context": portfolio_context,
        })

    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    pipeline.config = SimpleNamespace(report_language="zh")
    converted = pipeline._agent_result_to_analysis_result(
        graph, "AAPL", "Apple", ReportType.FULL, "fixture-graph", portfolio_context=portfolio_context,
    )
    return graph, pipeline, converted


def test_orchestrator_defaults_cannot_be_promoted_to_a_model_watch():
    graph, pipeline, report = _graph_report({"analysis_summary": "Only preliminary reporting"})

    assert graph.success and graph.dashboard["operation_advice"] == "观望"
    assert graph.dashboard["dashboard"]["core_conclusion"]["position_advice"]["has_position"]
    assert report.decision_action_source == "missing" and report.decision_initial_action is None
    assert report.decision_position_advice_sources == {"has_position": "missing", "no_position": "missing"}
    assert report.action is None
    _write_signal(pipeline, report).assert_not_called()


@pytest.mark.parametrize("payload", [
    {"analysis_summary": "Only preliminary reporting"},
    {"analysis_summary": "A direction was not provided", "trend_prediction": "—", "trend_prediction_source": "model"},
])
def test_orchestrator_missing_direction_is_not_model_authored(payload):
    graph, _, report = _graph_report(payload)

    assert graph.success and graph.trend_prediction_source == "unavailable"
    assert report.trend_prediction == payload.get("trend_prediction", "待结合更多阶段结果确认")
    assert report.to_dict()["trend_prediction_source"] == "unavailable"


def test_orchestrator_technical_fallback_stays_technical():
    graph, _, report = _graph_report({"analysis_summary": "Only preliminary reporting"},
                                     technical={"trend_score": 67, "ma_alignment": "bullish"})

    assert graph.trend_prediction_source == "technical"
    assert report.trend_prediction == "技术面bullish，趋势评分 67"
    assert report.to_dict()["trend_prediction_source"] == "technical"


def test_orchestrator_preserves_a_direct_forecast_without_assigning_the_aggregate_model():
    graph, _, report = _graph_report({"analysis_summary": "Neutral model forecast", "trend_prediction": "震荡"},
                                     technical={"trend_score": 67, "ma_alignment": "bullish"})

    assert graph.trend_prediction_source == "model"
    assert report.trend_prediction == "震荡"
    assert report.to_dict()["trend_prediction_source"] == "model"
    assert report.model_used == "requested/model"
    assert report.response_model is None


def test_direct_legacy_agent_result_keeps_explicit_dashboard_forecast():
    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    pipeline.config = SimpleNamespace(report_language="en")
    report = pipeline._agent_result_to_analysis_result(
        AgentResult(success=True, dashboard={"trend_prediction": "Bearish"}, model="route/aggregate"),
        "AAPL", "Apple", ReportType.FULL, "fixture-direct",
    )

    assert report.trend_prediction == "Bearish"
    assert report.to_dict()["trend_prediction_source"] == "model"
    assert report.response_model is None


def test_orchestrator_risk_adjustment_keeps_initial_model_action_and_genuine_final_watch():
    graph, pipeline, report = _graph_report({
        "decision_type": "buy", "action": "buy", "operation_advice": "买入", "sentiment_score": 75,
    }, risk=True)

    assert graph.runtime_facts.risk_override_application.applied
    assert report.decision_action_source == "model_action" and report.decision_initial_action == "buy"
    assert report.decision_position_advice_sources == {"has_position": "guardrail", "no_position": "guardrail"}
    assert report.action == "watch"
    assert report.dashboard["decision_score_calibration"]["guardrail_reason"] == "risk_veto_applied"
    _write_signal(pipeline, report).assert_called_once()


def test_orchestrator_preserves_model_holder_advice_before_completion():
    _, _, report = _graph_report({"analysis_summary": "Position-specific action", "dashboard": {"core_conclusion": {
        "position_advice": {"has_position": "减仓"},
    }}}, portfolio_context={"symbol": "AAPL", "quantity": 3})

    assert report.decision_action_source == "position_advice" and report.decision_initial_action == "reduce"
    assert report.action == "reduce"
    assert report.decision_position_advice_sources == {"has_position": "model", "no_position": "missing"}
