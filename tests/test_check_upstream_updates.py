# -*- coding: utf-8 -*-
"""Offline unit tests for scripts/check_upstream_updates.py."""

from __future__ import annotations

import json
from pathlib import Path

from scripts import check_upstream_updates as watch


def _commit(
    sha: str,
    title: str,
    files: tuple[str, ...] = (),
    *,
    date: str = "2026-12-08",
) -> watch.UpstreamCommit:
    return watch.UpstreamCommit(
        sha=sha,
        date=date,
        title=title,
        url=f"https://github.com/ZhuLinsen/daily_stock_analysis/commit/{sha}",
        files=files,
        pr_number=watch.extract_pr_number(title),
    )


def test_load_railway_overlay_manifest_parses_package_release(tmp_path: Path):
    sample = tmp_path / "package_release.py"
    sample.write_text(
        'WATCHLIST_SOURCES = {"watchlist_quotes.py": "src/services/watchlist_quotes.py"}\n'
        'REPAIR_SOURCES = ("src/analyzer.py", "src/core/pipeline.py", "src/services/us_sector_news.py")\n',
        encoding="utf-8",
    )
    overlay = watch.load_railway_overlay_manifest(sample)
    assert overlay == {
        "src/analyzer.py",
        "src/core/pipeline.py",
        "src/services/us_sector_news.py",
        "src/services/watchlist_quotes.py",
    }
    if watch.DEFAULT_PACKAGE_RELEASE_PATH.is_file():
        real_overlay = watch.load_railway_overlay_manifest()
        assert "src/analyzer.py" in real_overlay
        assert "src/core/pipeline.py" in real_overlay
        assert "src/services/us_sector_news.py" in real_overlay
        assert "src/services/watchlist_quotes.py" in real_overlay


def test_triage_classifies_us_fixes_features_and_skips_accurately():
    overlay = {"src/analyzer.py", "src/services/us_sector_news.py", "src/agent/executor.py"}

    us_fix = watch.triage_commit(
        _commit("aaaa1111", "fix: preserve US buy decisions without capital flow coverage (#2799)", ("src/analyzer.py",)),
        overlay_files=overlay,
    )
    assert us_fix.tier == "recommended"
    assert us_fix.conflict_level == "overlay"

    anchor_fix = watch.triage_commit(
        _commit("bbbb2222", "fix: screening hotspot never fabricates today for undated news (#2801)", ("src/services/screening_service.py",)),
        overlay_files=overlay,
    )
    assert anchor_fix.tier == "recommended"
    assert anchor_fix.conflict_level == "anchor"
    assert anchor_fix.matched_anchor_files == ("src/services/screening_service.py",)

    base_refactor = watch.triage_commit(
        _commit("cccc3333", "refactor(llm): completely remove LiteLLM, add native Azure/Cohere/Vertex (#2689)", ("src/analyzer.py",)),
        overlay_files=overlay,
    )
    assert base_refactor.tier == "evaluate"
    assert any("v3.36.0" in note for note in base_refactor.notes)

    ibkr_feat = watch.triage_commit(
        _commit("dddd4444", "feat: add IBKR Flex portfolio import for analysis (#2565)", ("src/services/portfolio_service.py",)),
        overlay_files=overlay,
    )
    assert ibkr_feat.tier == "evaluate"

    a_share_fix = watch.triage_commit(
        _commit("eeee5555", "feat: fall back to Tencent for A-share market statistics (#2798)", ("data_provider/tencent_fetcher.py",)),
        overlay_files=overlay,
    )
    assert a_share_fix.tier == "skip"

    desktop_fix = watch.triage_commit(
        _commit("ffff6666", "fix(desktop): sign nested frameworks on macOS x64 (#2787)", ("apps/dsa-desktop/scripts/sign.sh",)),
        overlay_files=overlay,
    )
    assert desktop_fix.tier == "skip"

    wecom_feat = watch.triage_commit(
        _commit("1111aaaa", "feat(bot): 企业微信智能机器人 Phase 2 (#2700)", ("bot/platforms/wecom_ai.py",)),
        overlay_files=overlay,
    )
    assert wecom_feat.tier == "skip"


def test_build_digest_filters_ported_and_ignored_prs_and_renders_markdown():
    overlay = {"src/analyzer.py", "src/services/screening_service.py"}
    commits = [
        _commit("10000001", "fix: preserve US buy decisions (#2799)", ("src/analyzer.py",), date="2026-12-07"),
        _commit("10000002", "fix(desktop): macOS signing (#2787)", ("apps/dsa-desktop/sign.sh",), date="2026-12-07"),
        _commit("10000003", "fix: guard Yahoo sector retry timeout (#2810)", ("src/services/us_sector_snapshot.py",), date="2026-12-09"),
        _commit("10000004", "feat: support US options implied move (#2811)", ("src/services/us_options.py",), date="2026-12-09"),
    ]
    releases = [
        watch.UpstreamRelease("v3.37.0", "v3.37.0", "2026-12-09", "https://github.com/ZhuLinsen/daily_stock_analysis/releases/tag/v3.37.0"),
    ]

    report = watch.build_digest(
        upstream_repo="ZhuLinsen/daily_stock_analysis",
        upstream_branch="main",
        base_ref="c170cf1f",
        head_sha="10000004",
        head_date="2026-12-09",
        total_commits=4,
        commits=commits,
        new_releases=releases,
        overlay_files=overlay,
        ported_prs={2799},
        ignored_prs={2787},
    )

    assert report.skipped_known_count == 2
    assert [x.commit.pr_number for x in report.recommended] == [2810]
    assert [x.commit.pr_number for x in report.evaluate] == [2811]
    assert report.skip == []
    assert report.has_updates is True
    assert report.actionable_count == 3

    md = watch.render_markdown_digest(report, generated_at="2026-12-09 01:00 UTC")
    assert "v3.37.0" in md
    assert "#2810" in md
    assert "#2811" in md
    assert "#2799" not in md
    assert "#2787" not in md


def test_main_cli_writes_outputs_and_updates_state(monkeypatch, tmp_path: Path):
    state_path = tmp_path / "state.json"
    md_path = tmp_path / "digest.md"
    json_path = tmp_path / "report.json"
    gh_out = tmp_path / "gh_output.txt"

    watch.save_state(
        state_path,
        {
            "upstream_repo": "ZhuLinsen/daily_stock_analysis",
            "upstream_branch": "main",
            "fork_base_tag": "v3.35.0",
            "target_fork_branch": "railway/v3.35.0",
            "last_checked_sha": "00000000",
            "last_checked_at": "2026-12-08",
            "last_seen_release": "v3.36.0",
            "ported_prs": [],
            "ignored_prs": [],
        },
    )

    sample = _commit("deadbeef1234", "fix: fix US yfinance close boundary (#2820)", ("data_provider/yfinance_fetcher.py",), date="2026-12-09")
    monkeypatch.setattr(watch, "fetch_upstream_commits", lambda *a, **kw: ([sample], "deadbeef1234", "2026-12-09", 1))
    monkeypatch.setattr(watch, "fetch_upstream_releases", lambda *a, **kw: [])

    rc = watch.main([
        "--state", str(state_path),
        "--output-md", str(md_path),
        "--output-json", str(json_path),
        "--github-output", str(gh_out),
        "--update-state",
    ])
    assert rc == 0
    assert "#2820" in md_path.read_text(encoding="utf-8")
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["has_updates"] is True
    assert len(payload["recommended"]) == 1
    updated_state = watch.load_state(state_path)
    assert updated_state["last_checked_sha"] == "deadbeef1234"
    outputs = dict(line.split("=", 1) for line in gh_out.read_text(encoding="utf-8").splitlines())
    assert outputs["has_updates"] == "true"
    assert outputs["recommended_count"] == "1"
