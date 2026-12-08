"""Run completed-session U.S. rules in the pinned v3.35.0 screening pipeline."""

from pathlib import Path
import sys


def replace(source: str, old: str, new: str, *, count: int = 1) -> str:
    if source.count(old) != count:
        raise RuntimeError(f"Unexpected v3.35.0 screening patch context: {old!r}")
    return source.replace(old, new)


def patch_snapshot(source: str) -> str:
    return replace(
        source,
        "    from src.services.screening.snapshot_us import fetch_us_snapshot\n\n    df = fetch_us_snapshot()",
        "    from src.services.screening.snapshot_us_watchlist import fetch_us_watchlist_snapshot\n"
        "\n    df = fetch_us_watchlist_snapshot()",
    )


def patch_pipeline(source: str) -> str:
    source = replace(
        source,
        '    _emit_progress(progress_callback, 25, "正在读取全市场快照")',
        '    _emit_progress(progress_callback, 25, "正在读取美股候选池" if market == "us" else "正在读取全市场快照")',
    )
    source = replace(
        source,
        '    snapshot_source = str(snapshot_df.attrs.get("snapshot_source", ""))',
        '    snapshot_source = str(snapshot_df.attrs.get("snapshot_source", ""))\n'
        '    snapshot_as_of = snapshot_df.attrs.get("snapshot_as_of")\n'
        '    snapshot_universe_count = snapshot_df.attrs.get("snapshot_universe_count")\n'
        '    snapshot_universe_fingerprint = snapshot_df.attrs.get("snapshot_universe_fingerprint")\n'
        '    snapshot_coverage_fingerprint = snapshot_df.attrs.get("snapshot_coverage_fingerprint")',
    )
    source = replace(
        source,
        "            snapshot_source=snapshot_source,",
        "            snapshot_source=snapshot_source,\n"
        "            snapshot_as_of=snapshot_as_of,\n"
        "            snapshot_universe_count=snapshot_universe_count,\n"
        "            snapshot_universe_fingerprint=snapshot_universe_fingerprint,\n"
        "            snapshot_coverage_fingerprint=snapshot_coverage_fingerprint,",
        count=2,
    )
    source = replace(
        source,
        '        picks.append(Pick(\n            rank=i + 1,',
        '        daily_observation = row.get("daily_observation")\n'
        '        picks.append(Pick(\n'
        '            daily_observation=daily_observation if isinstance(daily_observation, dict) else None,\n'
        '            rank=i + 1,',
    )
    return replace(
        source,
        "\n        snapshot_source=snapshot_source,",
        "\n        snapshot_source=snapshot_source,\n"
        "        snapshot_as_of=snapshot_as_of,\n"
        "        snapshot_universe_count=snapshot_universe_count,\n"
        "        snapshot_universe_fingerprint=snapshot_universe_fingerprint,\n"
        "        snapshot_coverage_fingerprint=snapshot_coverage_fingerprint,",
    )


def patch_models(source: str) -> str:
    source = replace(
        source,
        '    daily_source: str = ""\n    factor_scores:',
        '    daily_source: str = ""\n    daily_observation: dict[str, Any] | None = None\n    factor_scores:',
    )
    return replace(
        source,
        '    snapshot_source: str = ""\n    source_errors: list[str] = field(default_factory=list)\n'
        '    deep_analysis_requested: bool = False',
        '    snapshot_source: str = ""\n    source_errors: list[str] = field(default_factory=list)\n'
        '    snapshot_as_of: str | None = None\n'
        '    snapshot_universe_count: int | None = None\n'
        '    snapshot_universe_fingerprint: str | None = None\n'
        '    snapshot_coverage_fingerprint: str | None = None\n'
        '    deep_analysis_requested: bool = False',
    )


def patch_service(source: str) -> str:
    if 'response["screening_completed_at"]' not in source:
        source = replace(
            source,
            '        if self.db_manager is not None:\n            self.db_manager.save_screening_run(response)',
            '        response["selection_variant_enabled"] = bool(selection_seed.strip())\n'
            '        response["requested_max_results"] = max_results\n'
            '        response["screening_completed_at"] = datetime.now(timezone.utc).isoformat()\n'
            '        if self.db_manager is not None:\n            self.db_manager.save_screening_run(response)',
        )
    source = replace(
        source,
        'from src.services.screening.source_guard import parse_source_timeout_seconds\n',
        'from src.services.screening.source_guard import parse_source_timeout_seconds\n'
        'from src.services.screening.snapshot_signals import US_COMPLETED_SESSION_STRATEGIES, describe_signal_observations\n',
    )
    source = replace(
        source,
        '        _emit_screening_progress(\n'
        '            progress_callback,\n'
        '            92,\n'
        '            "正在补充入选股票的新闻与事件",\n'
        '        )\n'
        '        selected, dsa_enrichment = _enrich_candidates_with_dsa(selected, candidate_context_cache=candidate_context_cache)',
        '        if market == "us" and strategy in US_COMPLETED_SESSION_STRATEGIES:\n'
        '            dsa_enrichment = {"enabled": False, "requested_count": 0, "enriched_count": 0, "warnings": []}\n'
        '        else:\n'
        '            _emit_screening_progress(progress_callback, 92, "正在补充入选股票的新闻与事件")\n'
        '            selected, dsa_enrichment = _enrich_candidates_with_dsa(\n'
        '                selected, candidate_context_cache=candidate_context_cache,\n'
        '            )',
    )
    source = replace(
        source,
        '        if self.db_manager is not None:\n            self.db_manager.save_screening_run(response)',
        '        if raw_data.get("snapshot_as_of"):\n'
        '            response["snapshot_as_of"] = raw_data["snapshot_as_of"]\n'
        '            response["snapshot_universe_count"] = raw_data["snapshot_universe_count"]\n'
        '            for key in ("snapshot_universe_fingerprint", "snapshot_coverage_fingerprint"):\n'
        '                if raw_data.get(key):\n'
        '                    response[key] = raw_data[key]\n'
        '        if self.db_manager is not None:\n            self.db_manager.save_screening_run(response)',
    )
    source = replace(
        source,
        '        warnings = _collect_screening_warning_messages(raw_data)\n        response = {',
        '        if market == "us" and strategy in US_COMPLETED_SESSION_STRATEGIES:\n'
        '            from src.services.screening.snapshot_us_watchlist import us_basic_risk\n'
        '\n'
        '            for candidate in selected:\n'
        '                candidate["basic_risk"] = us_basic_risk(\n'
        '                    candidate.get("code"), candidate.get("daily_observation"),\n'
        '                    snapshot_session=raw_data.get("snapshot_as_of"),\n'
        '                )\n'
        '        warnings = _collect_screening_warning_messages(raw_data)\n        response = {',
    )
    source = replace(
        source,
        '    if not why_now:\n        why_now.append(',
        '''\
    raw = candidate.get("raw")
    daily_observation = raw.get("daily_observation") if isinstance(raw, dict) else None
    if isinstance(daily_observation, dict):
        from src.services.screening.snapshot_us_watchlist import completed_us_daily_observation

        observation = completed_us_daily_observation(daily_observation)
        if observation is not None:
            normalized["daily_observation"] = observation
            why_now.append(
                _explanation_item(
                    "completed_us_session",
                    (
                        f'{observation["session_date"]} 美东已收盘，'
                        f'复权收盘价 {observation["adjusted_close"]:,.2f} 美元，'
                        f'涨跌幅 {observation["change_pct"]:+.2f}%，'
                        f'估算成交额 {observation["estimated_dollar_volume"]:,.2f} 美元。'
                    ),
                    source=observation["source"],
                    quality="observed",
                )
            )
            for field, text, value in describe_signal_observations(observation.get("signals"), factor_weights or {}):
                why_now.append(_explanation_item(field, text, source=observation["source"], quality="observed", value=value))

    if not why_now:
        why_now.append(''',
    )
    source = replace(
        source,
        '    with _screening_runtime_env(config, max_results=max_results):\n'
        '        pipeline_config = ScreeningPipelineConfig.from_env()\n'
        '        pipeline_context = _build_screening_context(\n'
        '            config,\n'
        '            max_results=max_results,\n'
        '            include_news=pipeline_config.has_llm_config(),\n'
        '            candidate_context_cache=candidate_context_cache,\n'
        '        )',
        '    use_us_rules = market == "us" and strategy in US_COMPLETED_SESSION_STRATEGIES\n'
        '    with _screening_runtime_env(config, max_results=max_results):\n'
        '        pipeline_config = ScreeningPipelineConfig.from_env()\n'
        '        if use_us_rules:\n'
        '            pipeline_context = None\n'
        '            pipeline_config.llm_max_candidates = max_results\n'
        '            pipeline_config.risk_enabled = False\n'
        '            pipeline_config.portfolio_diversity_enabled = False\n'
        '        else:\n'
        '            pipeline_context = _build_screening_context(\n'
        '                config, max_results=max_results,\n'
        '                include_news=pipeline_config.has_llm_config(),\n'
        '                candidate_context_cache=candidate_context_cache,\n'
        '            )',
    )
    source = replace(
        source,
        '            use_llm=True,\n            selection_seed=selection_seed,',
        '            use_llm=not use_us_rules,\n'
        '            industry_provider="none" if use_us_rules else None,\n'
        '            industry_map_files=[] if use_us_rules else None,\n'
        '            daily_enrich=False if use_us_rules else None,\n'
        '            post_analyzers=[] if use_us_rules else None,\n'
        '            selection_seed=selection_seed,',
    )
    return source


def main() -> None:
    root, output = map(Path, sys.argv[1:3])
    service_source = Path(sys.argv[3]) if len(sys.argv) > 3 else root / "src/services/screening_service.py"
    output.mkdir(parents=True, exist_ok=True)
    for filename, transform in (
        ("src/services/screening/snapshot.py", patch_snapshot),
        ("src/services/screening/pipeline.py", patch_pipeline),
        ("src/services/screening/models.py", patch_models),
        ("src/services/screening_service.py", patch_service),
    ):
        source_path = root / filename
        if transform is patch_service:
            source_path = service_source
        elif transform in (patch_models, patch_pipeline):
            source_path = service_source.parent / "screening" / source_path.name
        patched = transform(source_path.read_text(encoding="utf-8"))
        compile(patched, filename, "exec")
        (output / source_path.name).write_text(patched, encoding="utf-8")


if __name__ == "__main__":
    main()
