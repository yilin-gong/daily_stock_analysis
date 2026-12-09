#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Inspect upstream ZhuLinsen/daily_stock_analysis updates and triage applicability for this US Railway fork.

Stdlib-only by design so it runs cleanly in GitHub Actions without installing project dependencies.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATE_PATH = REPO_ROOT / "railway" / "upstream_watch_state.json"
DEFAULT_PACKAGE_RELEASE_PATH = REPO_ROOT / "railway" / "package_release.py"

# Files patched via exact string replacement in railway/Dockerfile or railway/patch_*.py.
DOCKERFILE_PATCHED_FILES = frozenset({
    "api/v1/endpoints/agent.py",
    "src/agent/chat_object_decision.py",
    "src/core/pipeline.py",
    "src/llm/local_cli_backend.py",
    "src/services/generation_backend_status_service.py",
    "src/services/history_service.py",
    "src/services/intelligence_service.py",
    "src/services/screening_service.py",
    "src/services/system_config_service.py",
})

_PR_NUMBER_RE = re.compile(r"\(#(\d+)\)")
_COMMIT_TYPE_RE = re.compile(r"^(feat|fix|perf|refactor|docs|ci|test|chore|build|style)(?:\([^)]*\))?:", re.I)

_SKIP_ONLY_PREFIXES = (
    "docs/",
    "apps/dsa-desktop/",
    "apps/dsa-site/",
    ".github/",
    "tests/",
)
_SKIP_ONLY_FILES = frozenset({
    "README.md",
    "README_EN.md",
    "AGENTS.md",
    "CLAUDE.md",
    "SKILL.md",
})

_NON_US_FILE_PATTERNS = (
    re.compile(r"(?:^|/)(?:akshare|efinance|tushare|pytdx|baostock|tencent|eastmoney)_", re.I),
    re.compile(r"(?:^|/)(?:wecom|feishu|lark|dingtalk|serverchan|pushplus|pushover)", re.I),
    re.compile(r"(?:^|/)bot/platforms/(?:wecom|feishu|dingtalk)", re.I),
    re.compile(r"(?:^|/)apps/dsa-desktop/", re.I),
    re.compile(r"(?:^|/)apps/dsa-site/", re.I),
)

_NON_US_TITLE_RE = re.compile(
    r"\b(?:a-share|a股|沪深|北交所|创业板|科创板|star\s*689|asx|\.ax\b|tencent|腾讯|tushare|baostock|"
    r"efinance|pytdx|企微|企业微信|wecom|飞书|feishu|lark|钉钉|dingtalk|server酱|serverchan|pushover|"
    r"pushplus|macos|windows\s+dependency|desktop\s+local|nested\s+frameworks)\b",
    re.I,
)

_US_OR_CORE_FILE_PATTERNS = (
    re.compile(r"(?:^|/)us_", re.I),
    re.compile(r"(?:^|/)(?:yfinance|finnhub|alphavantage|alpaca|ibkr|tradytics)", re.I),
    re.compile(r"^src/(?:analyzer|market_analyzer|search_service|storage|config)\.py$"),
    re.compile(r"^src/core/(?:pipeline|trading_calendar|market_review|backtest_engine|config_manager)\.py$"),
    re.compile(
        r"^src/services/(?:intelligence_service|news_article_metadata|report_news_evidence|"
        r"stock_move_|alert_|backtest_|portfolio_|screening|watchlist|market_structure|market_hotspot|"
        r"run_diagnostics|codex_web_search)"
    ),
    re.compile(r"^src/agent/(?:executor|orchestrator|events|runner|chat_executor|llm_adapter)\.py$"),
    re.compile(r"^src/utils/(?:data_processing|sniper_points)\.py$"),
    re.compile(r"^data_provider/base\.py$"),
    re.compile(r"^apps/dsa-web/src/"),
)

_US_OR_CORE_TITLE_RE = re.compile(
    r"\b(?:us\b|u\.s\.|美股|yfinance|finnhub|alpaca|sec\b|edgar|ibkr|portfolio|持仓|backtest|回测|"
    r"alert|告警|screening|选股|hotspot|热点|sector|板块|market\s+review|大盘复盘|non-finite|"
    r"volume_spike|sniper|agent|sse|watchlist|自选|ex-dividend|news|新闻|codex)\b",
    re.I,
)

_BASE_UPGRADE_RE = re.compile(
    r"\b(?:remove\s+litellm|zero-litellm|native\s+4-protocol|httpx\+sse\s+transport|litellm\s+behind\s+unified)\b",
    re.I,
)


@dataclass(frozen=True)
class UpstreamCommit:
    sha: str
    date: str
    title: str
    url: str
    author: str = ""
    files: tuple[str, ...] = ()
    pr_number: int | None = None


@dataclass(frozen=True)
class TriagedCommit:
    commit: UpstreamCommit
    tier: str  # "recommended" | "evaluate" | "skip"
    reason: str
    conflict_level: str  # "anchor" | "overlay" | "low"
    matched_overlay_files: tuple[str, ...] = ()
    matched_anchor_files: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class UpstreamRelease:
    tag_name: str
    name: str
    published_at: str
    url: str
    body: str = ""


@dataclass
class DigestReport:
    upstream_repo: str
    upstream_branch: str
    base_ref: str
    head_sha: str
    head_date: str
    total_commits: int
    skipped_known_count: int
    new_releases: list[UpstreamRelease] = field(default_factory=list)
    recommended: list[TriagedCommit] = field(default_factory=list)
    evaluate: list[TriagedCommit] = field(default_factory=list)
    skip: list[TriagedCommit] = field(default_factory=list)

    @property
    def has_updates(self) -> bool:
        return bool(self.new_releases or self.recommended or self.evaluate or self.skip)

    @property
    def actionable_count(self) -> int:
        return len(self.recommended) + len(self.evaluate) + len(self.new_releases)


def extract_pr_number(title: str) -> int | None:
    match = _PR_NUMBER_RE.search(title or "")
    return int(match.group(1)) if match else None


def load_railway_overlay_manifest(package_release_path: Path = DEFAULT_PACKAGE_RELEASE_PATH) -> set[str]:
    """Parse REPAIR_SOURCES and WATCHLIST_SOURCES from railway/package_release.py using AST."""
    if not package_release_path.is_file():
        return set()
    try:
        tree = ast.parse(package_release_path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return set()

    overlay: set[str] = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if "REPAIR_SOURCES" in targets:
            try:
                values = ast.literal_eval(node.value)
            except (ValueError, SyntaxError):
                continue
            if isinstance(values, (list, tuple, set)):
                overlay.update(str(v) for v in values if isinstance(v, str))
        elif "WATCHLIST_SOURCES" in targets:
            try:
                mapping = ast.literal_eval(node.value)
            except (ValueError, SyntaxError):
                continue
            if isinstance(mapping, dict):
                overlay.update(str(v) for v in mapping.values() if isinstance(v, str))
    return overlay


def _is_only_low_value_paths(files: Sequence[str]) -> bool:
    if not files:
        return False
    for path in files:
        if path in _SKIP_ONLY_FILES or any(path.startswith(prefix) for prefix in _SKIP_ONLY_PREFIXES):
            continue
        return False
    return True


def _is_non_us_only_files(files: Sequence[str]) -> bool:
    code_files = [
        path for path in files
        if path not in _SKIP_ONLY_FILES and not any(path.startswith(p) for p in ("docs/", "tests/", ".github/"))
    ]
    if not code_files:
        return False
    return all(any(pattern.search(path) for pattern in _NON_US_FILE_PATTERNS) for path in code_files)


def triage_commit(
    commit: UpstreamCommit,
    *,
    overlay_files: set[str],
    anchor_files: frozenset[str] = DOCKERFILE_PATCHED_FILES,
) -> TriagedCommit:
    """Classify a single upstream commit for this US-focused Railway fork."""
    title = commit.title.strip()
    files = commit.files
    type_match = _COMMIT_TYPE_RE.match(title)
    commit_type = type_match.group(1).lower() if type_match else ""

    matched_anchors = tuple(sorted(f for f in files if f in anchor_files))
    matched_overlay = tuple(sorted(f for f in files if f in overlay_files and f not in anchor_files))
    if matched_anchors:
        conflict_level = "anchor"
    elif matched_overlay:
        conflict_level = "overlay"
    else:
        conflict_level = "low"

    notes: list[str] = []
    if matched_anchors:
        notes.append(f"触碰 Dockerfile/patch 锚点文件: {', '.join(matched_anchors[:4])}")
    elif matched_overlay:
        notes.append(f"触碰 Railway overlay 文件: {', '.join(matched_overlay[:4])}")

    # 1. Major base-image architectural refactor (e.g. LiteLLM removal) -> evaluate on base upgrade
    if _BASE_UPGRADE_RE.search(title):
        notes.append("底座级重构：建议等整体升级 railway/v3.36.0 时再一次性迁移")
        return TriagedCommit(
            commit=commit,
            tier="evaluate",
            reason="上游核心架构升级（与当前 v3.35.0 底座锚点冲突风险高）",
            conflict_level=conflict_level,
            matched_overlay_files=matched_overlay,
            matched_anchor_files=matched_anchors,
            notes=tuple(notes),
        )

    # 2. Pure docs/CI/tests/desktop/site changes -> skip
    if commit_type in {"docs", "ci", "test", "chore", "style", "build"} and not matched_anchors:
        if not files or _is_only_low_value_paths(files):
            return TriagedCommit(
                commit=commit,
                tier="skip",
                reason="文档 / CI / 测试 / 维护性变更",
                conflict_level=conflict_level,
                matched_overlay_files=matched_overlay,
                matched_anchor_files=matched_anchors,
                notes=tuple(notes),
            )
    if _is_only_low_value_paths(files):
        return TriagedCommit(
            commit=commit,
            tier="skip",
            reason="仅涉及文档、桌面端、官网或测试文件",
            conflict_level=conflict_level,
            matched_overlay_files=matched_overlay,
            matched_anchor_files=matched_anchors,
            notes=tuple(notes),
        )

    # 3. Non-US market / Chinese IM bot / Desktop exclusive changes -> skip
    non_us_title = bool(_NON_US_TITLE_RE.search(title))
    us_title = bool(_US_OR_CORE_TITLE_RE.search(title))
    if (_is_non_us_only_files(files) or (non_us_title and not us_title)) and not (
        any(re.search(r"(?:^|/)us_|yfinance|finnhub|alpaca", f, re.I) for f in files)
    ):
        return TriagedCommit(
            commit=commit,
            tier="skip",
            reason="A股/澳股/中文机器人/桌面端专属改动",
            conflict_level=conflict_level,
            matched_overlay_files=matched_overlay,
            matched_anchor_files=matched_anchors,
            notes=tuple(notes),
        )

    touches_us_or_core = any(
        any(pattern.search(path) for pattern in _US_OR_CORE_FILE_PATTERNS)
        for path in files
    )
    touches_overlay = bool(matched_overlay or matched_anchors)

    # 4. Bugfix / performance fix touching US/core/overlay -> recommended
    if commit_type in {"fix", "perf"} and (touches_us_or_core or touches_overlay or us_title):
        reason = "美股/核心链路 Bug 修复或性能优化" if commit_type == "fix" else "核心链路性能优化"
        return TriagedCommit(
            commit=commit,
            tier="recommended",
            reason=reason,
            conflict_level=conflict_level,
            matched_overlay_files=matched_overlay,
            matched_anchor_files=matched_anchors,
            notes=tuple(notes),
        )

    # 5. Feature / refactor touching US/core/overlay -> evaluate
    if touches_us_or_core or touches_overlay or us_title:
        reason = "通用新功能或重构（需结合本 fork 定制评估是否引入）"
        return TriagedCommit(
            commit=commit,
            tier="evaluate",
            reason=reason,
            conflict_level=conflict_level,
            matched_overlay_files=matched_overlay,
            matched_anchor_files=matched_anchors,
            notes=tuple(notes),
        )

    return TriagedCommit(
        commit=commit,
        tier="skip",
        reason="未命中美股核心路径或 Railway overlay 范围",
        conflict_level=conflict_level,
        matched_overlay_files=matched_overlay,
        matched_anchor_files=matched_anchors,
        notes=tuple(notes),
    )


def _github_get_json(url: str, *, token: str | None = None, timeout: float = 20.0) -> Any:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "daily-stock-analysis-upstream-watch",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _github_post_json(
    url: str,
    payload: Mapping[str, Any],
    *,
    token: str | None = None,
    method: str = "POST",
    timeout: float = 20.0,
) -> Any:
    headers = {
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
        "User-Agent": "daily-stock-analysis-upstream-watch",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def fetch_upstream_releases(
    upstream_repo: str,
    *,
    last_seen_release: str | None = None,
    token: str | None = None,
    limit: int = 5,
) -> list[UpstreamRelease]:
    url = f"https://api.github.com/repos/{upstream_repo}/releases?per_page={limit}"
    rows = _github_get_json(url, token=token)
    if not isinstance(rows, list):
        return []
    releases: list[UpstreamRelease] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("draft"):
            continue
        tag = str(row.get("tag_name") or "").strip()
        if not tag:
            continue
        if last_seen_release and tag == last_seen_release:
            break
        releases.append(
            UpstreamRelease(
                tag_name=tag,
                name=str(row.get("name") or tag).strip(),
                published_at=str(row.get("published_at") or "")[:10],
                url=str(row.get("html_url") or ""),
                body=str(row.get("body") or ""),
            )
        )
    return releases


def fetch_upstream_commits(
    upstream_repo: str,
    base_ref: str,
    upstream_branch: str,
    *,
    token: str | None = None,
    max_file_lookups: int = 60,
) -> tuple[list[UpstreamCommit], str, str, int]:
    """Compare base_ref...upstream_branch and enrich commits with changed file lists."""
    encoded_base = urllib.parse.quote(base_ref, safe="")
    encoded_head = urllib.parse.quote(upstream_branch, safe="")
    compare_url = f"https://api.github.com/repos/{upstream_repo}/compare/{encoded_base}...{encoded_head}"
    payload = _github_get_json(compare_url, token=token)
    raw_commits = payload.get("commits") if isinstance(payload, dict) else []
    total_commits = int(payload.get("total_commits") or len(raw_commits)) if isinstance(payload, dict) else 0
    if not raw_commits:
        base_commit = (payload or {}).get("base_commit") or {}
        base_sha = str(base_commit.get("sha") or base_ref)
        base_date = str(((base_commit.get("commit") or {}).get("committer") or {}).get("date") or "")[:10]
        return [], base_sha, base_date, 0

    head_entry = raw_commits[-1]
    head_sha = str(head_entry.get("sha") or "")
    head_date = str(((head_entry.get("commit") or {}).get("committer") or {}).get("date") or "")[:10]

    # Inspect the newest commits first if the compare span is large.
    selected = raw_commits[-max_file_lookups:] if len(raw_commits) > max_file_lookups else raw_commits
    commits: list[UpstreamCommit] = []
    for entry in selected:
        sha = str(entry.get("sha") or "")
        commit_obj = entry.get("commit") or {}
        message = str(commit_obj.get("message") or "")
        title = message.splitlines()[0].strip() if message else ""
        date_str = str((commit_obj.get("committer") or {}).get("date") or "")[:10]
        author = str((commit_obj.get("author") or {}).get("name") or "")
        html_url = str(entry.get("html_url") or f"https://github.com/{upstream_repo}/commit/{sha}")

        files: tuple[str, ...] = ()
        if sha:
            try:
                detail = _github_get_json(
                    f"https://api.github.com/repos/{upstream_repo}/commits/{sha}",
                    token=token,
                )
                file_rows = detail.get("files") if isinstance(detail, dict) else []
                if isinstance(file_rows, list):
                    files = tuple(
                        str(item["filename"])
                        for item in file_rows
                        if isinstance(item, dict) and isinstance(item.get("filename"), str)
                    )
            except Exception:
                files = ()

        commits.append(
            UpstreamCommit(
                sha=sha,
                date=date_str,
                title=title,
                url=html_url,
                author=author,
                files=files,
                pr_number=extract_pr_number(title),
            )
        )
    return commits, head_sha, head_date, total_commits


def build_digest(
    *,
    upstream_repo: str,
    upstream_branch: str,
    base_ref: str,
    head_sha: str,
    head_date: str,
    total_commits: int,
    commits: Iterable[UpstreamCommit],
    new_releases: Sequence[UpstreamRelease],
    overlay_files: set[str],
    ported_prs: set[int],
    ignored_prs: set[int],
) -> DigestReport:
    report = DigestReport(
        upstream_repo=upstream_repo,
        upstream_branch=upstream_branch,
        base_ref=base_ref,
        head_sha=head_sha,
        head_date=head_date,
        total_commits=total_commits,
        skipped_known_count=0,
        new_releases=list(new_releases),
    )
    for commit in reversed(list(commits)):
        if commit.pr_number is not None and (commit.pr_number in ported_prs or commit.pr_number in ignored_prs):
            report.skipped_known_count += 1
            continue
        triaged = triage_commit(commit, overlay_files=overlay_files)
        if triaged.tier == "recommended":
            report.recommended.append(triaged)
        elif triaged.tier == "evaluate":
            report.evaluate.append(triaged)
        else:
            report.skip.append(triaged)
    return report


def _conflict_badge(level: str) -> str:
    if level == "anchor":
        return "⚠️ 触碰补丁锚点"
    if level == "overlay":
        return "📦 触碰 Railway Overlay"
    return "✅ 低冲突"


def render_markdown_digest(report: DigestReport, *, generated_at: str | None = None) -> str:
    stamp = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"# 上游仓库每日巡检简报（{report.upstream_repo}）",
        "",
        f"- **巡检时间**：{stamp}",
        f"- **对比区间**：`{report.base_ref[:10]}` → `{report.head_sha[:10]}`（最新提交日期 `{report.head_date or 'N/A'}`）",
        f"- **区间新增提交**：{report.total_commits}（已过滤已知/已合入 PR：{report.skipped_known_count}）",
        f"- **结论统计**：🔴 建议引入 **{len(report.recommended)}** ｜ 🟡 按需评估 **{len(report.evaluate)}** ｜ ⚪ 可跳过 **{len(report.skip)}** ｜ 🏷️ 新 Release **{len(report.new_releases)}**",
        "",
    ]

    if not report.has_updates:
        lines.append("> 上游暂无新的未处理更新。")
        return "\n".join(lines) + "\n"

    if report.new_releases:
        lines.extend(["## 🏷️ 上游新版本 Release", ""])
        for rel in report.new_releases:
            lines.append(f"- **[{rel.tag_name}]({rel.url})**（{rel.published_at}）：{rel.name}")
        lines.append("")

    if report.recommended:
        lines.extend(["## 🔴 强烈建议引入（美股 / 核心修复）", ""])
        for item in report.recommended:
            c = item.commit
            pr_tag = f" PR `#{c.pr_number}`" if c.pr_number else ""
            lines.append(
                f"- [ ] **{c.date}** [`{c.sha[:8]}`]({c.url}){pr_tag} — {c.title}"
                f"  \n  原因：{item.reason} ｜ 冲突评估：{_conflict_badge(item.conflict_level)}"
            )
            for note in item.notes:
                lines.append(f"  - {note}")
        lines.append("")

    if report.evaluate:
        lines.extend(["## 🟡 按需评估（通用新功能 / 性能 / 架构变更）", ""])
        for item in report.evaluate:
            c = item.commit
            pr_tag = f" PR `#{c.pr_number}`" if c.pr_number else ""
            lines.append(
                f"- [ ] **{c.date}** [`{c.sha[:8]}`]({c.url}){pr_tag} — {c.title}"
                f"  \n  原因：{item.reason} ｜ 冲突评估：{_conflict_badge(item.conflict_level)}"
            )
            for note in item.notes:
                lines.append(f"  - {note}")
        lines.append("")

    if report.skip:
        lines.extend([
            "<details>",
            f"<summary>⚪ 大概率无需引入（共 {len(report.skip)} 条：A股/澳股/中文渠道/桌面端/文档CI）</summary>",
            "",
        ])
        for item in report.skip:
            c = item.commit
            lines.append(f"- `{c.date}` [`{c.sha[:8]}`]({c.url}) {c.title} — *{item.reason}*")
        lines.extend(["", "</details>", ""])

    lines.extend([
        "---",
        "提示：吸收或决定忽略某个上游 PR 后，可将其编号加入 `railway/upstream_watch_state.json` 的 `ported_prs` 或 `ignored_prs` 以免重复提醒。",
        "",
    ])
    return "\n".join(lines)


def report_to_dict(report: DigestReport) -> dict[str, Any]:
    def _serialize_item(item: TriagedCommit) -> dict[str, Any]:
        return {
            "sha": item.commit.sha,
            "date": item.commit.date,
            "title": item.commit.title,
            "url": item.commit.url,
            "pr_number": item.commit.pr_number,
            "tier": item.tier,
            "reason": item.reason,
            "conflict_level": item.conflict_level,
            "matched_overlay_files": list(item.matched_overlay_files),
            "matched_anchor_files": list(item.matched_anchor_files),
            "notes": list(item.notes),
        }

    return {
        "upstream_repo": report.upstream_repo,
        "upstream_branch": report.upstream_branch,
        "base_ref": report.base_ref,
        "head_sha": report.head_sha,
        "head_date": report.head_date,
        "total_commits": report.total_commits,
        "skipped_known_count": report.skipped_known_count,
        "has_updates": report.has_updates,
        "actionable_count": report.actionable_count,
        "new_releases": [
            {"tag_name": r.tag_name, "name": r.name, "published_at": r.published_at, "url": r.url}
            for r in report.new_releases
        ],
        "recommended": [_serialize_item(x) for x in report.recommended],
        "evaluate": [_serialize_item(x) for x in report.evaluate],
        "skip": [_serialize_item(x) for x in report.skip],
    }


def upsert_tracking_issue(
    repo: str,
    markdown: str,
    *,
    token: str,
    issue_title: str = "[Upstream Watch] 上游更新每日巡检",
) -> str | None:
    """Create or comment on a tracking issue if Issues are enabled on the target fork."""
    repo_info = _github_get_json(f"https://api.github.com/repos/{repo}", token=token)
    if not isinstance(repo_info, dict) or not repo_info.get("has_issues"):
        return None
    issues = _github_get_json(
        f"https://api.github.com/repos/{repo}/issues?state=open&per_page=30",
        token=token,
    )
    existing = next(
        (item for item in (issues or []) if isinstance(item, dict) and item.get("title") == issue_title),
        None,
    )
    if existing is not None:
        number = existing["number"]
        _github_post_json(
            f"https://api.github.com/repos/{repo}/issues/{number}/comments",
            {"body": markdown},
            token=token,
        )
        _github_post_json(
            f"https://api.github.com/repos/{repo}/issues/{number}",
            {"body": markdown},
            token=token,
            method="PATCH",
        )
        return str(existing.get("html_url") or "")
    created = _github_post_json(
        f"https://api.github.com/repos/{repo}/issues",
        {"title": issue_title, "body": markdown},
        token=token,
    )
    return str(created.get("html_url") or "")


def send_optional_notifications(report: DigestReport, *, digest_url: str = "") -> list[str]:
    """Send concise optional push notifications if Telegram or custom webhook secrets are configured."""
    if not report.has_updates or report.actionable_count == 0:
        return []
    sent: list[str] = []
    summary_lines = [
        f"上游 {report.upstream_repo} 有新更新：",
        f"建议引入 {len(report.recommended)} 条｜按需评估 {len(report.evaluate)} 条｜新版本 {len(report.new_releases)} 个",
    ]
    for item in report.recommended[:5]:
        summary_lines.append(f"• {item.commit.title}")
    if digest_url:
        summary_lines.append(f"详情：{digest_url}")
    text = "\n".join(summary_lines)

    tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if tg_token and tg_chat:
        try:
            body = json.dumps({"chat_id": tg_chat, "text": text, "disable_web_page_preview": True}).encode("utf-8")
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15):
                sent.append("telegram")
        except Exception as exc:
            print(f"[upstream-watch] telegram notification failed: {type(exc).__name__}", file=sys.stderr)

    webhook_raw = os.getenv("CUSTOM_WEBHOOK_URLS", "").strip()
    if webhook_raw:
        for url in [part.strip() for part in webhook_raw.split(",") if part.strip()]:
            if not url.startswith(("http://", "https://")):
                continue
            try:
                body = json.dumps({"msgtype": "text", "text": {"content": text}, "content": text}).encode("utf-8")
                req = urllib.request.Request(
                    url,
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=15):
                    sent.append("webhook")
            except Exception as exc:
                print(f"[upstream-watch] webhook notification failed: {type(exc).__name__}", file=sys.stderr)
    return sent


def load_state(state_path: Path) -> dict[str, Any]:
    if not state_path.is_file():
        return {
            "upstream_repo": "ZhuLinsen/daily_stock_analysis",
            "upstream_branch": "main",
            "fork_base_tag": "v3.35.0",
            "target_fork_branch": "railway/v3.35.0",
            "last_checked_sha": "v3.35.0",
            "last_checked_at": "",
            "last_seen_release": "v3.35.0",
            "ported_prs": [],
            "ignored_prs": [],
        }
    return json.loads(state_path.read_text(encoding="utf-8"))


def save_state(state_path: Path, state: Mapping[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check upstream daily_stock_analysis updates for this fork.")
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE_PATH, help="Path to upstream_watch_state.json")
    parser.add_argument(
        "--package-release",
        type=Path,
        default=DEFAULT_PACKAGE_RELEASE_PATH,
        help="Path to railway/package_release.py for overlay conflict detection",
    )
    parser.add_argument("--since-ref", default="", help="Override base commit/tag instead of state.last_checked_sha")
    parser.add_argument("--max-file-lookups", type=int, default=60, help="Cap per-commit file detail API calls")
    parser.add_argument("--output-md", type=Path, default=None, help="Write Markdown digest to file")
    parser.add_argument("--output-json", type=Path, default=None, help="Write JSON report to file")
    parser.add_argument("--github-output", type=Path, default=None, help="Write step outputs for GitHub Actions")
    parser.add_argument("--update-state", action="store_true", help="Advance cursor in state file when new commits exist")
    parser.add_argument("--post-issue-repo", default="", help="Owner/repo to create/update a tracking Issue if enabled")
    parser.add_argument("--notify", action="store_true", help="Send optional Telegram/Webhook notification if configured")
    parser.add_argument("--digest-url", default="", help="Optional link included in push notifications")
    args = parser.parse_args(argv)

    token = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or None
    state = load_state(args.state)
    upstream_repo = str(state.get("upstream_repo") or "ZhuLinsen/daily_stock_analysis")
    upstream_branch = str(state.get("upstream_branch") or "main")
    since_ref = args.since_ref.strip()
    base_ref = since_ref or str(state.get("last_checked_sha") or state.get("fork_base_tag") or "v3.35.0")
    if since_ref:
        last_seen_release = since_ref if since_ref.startswith("v") else str(state.get("last_seen_release") or "")
    else:
        last_seen_release = str(state.get("last_seen_release") or "")
    ported_prs = {int(n) for n in state.get("ported_prs", []) if isinstance(n, int)}
    ignored_prs = {int(n) for n in state.get("ignored_prs", []) if isinstance(n, int)}
    overlay_files = load_railway_overlay_manifest(args.package_release)

    try:
        commits, head_sha, head_date, total_commits = fetch_upstream_commits(
            upstream_repo,
            base_ref,
            upstream_branch,
            token=token,
            max_file_lookups=max(1, args.max_file_lookups),
        )
        new_releases = fetch_upstream_releases(
            upstream_repo,
            last_seen_release=last_seen_release or None,
            token=token,
        )
    except urllib.error.HTTPError as exc:
        print(f"[upstream-watch] GitHub API HTTP {exc.code}: {exc.reason}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"[upstream-watch] Failed to query upstream: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    report = build_digest(
        upstream_repo=upstream_repo,
        upstream_branch=upstream_branch,
        base_ref=base_ref,
        head_sha=head_sha,
        head_date=head_date,
        total_commits=total_commits,
        commits=commits,
        new_releases=new_releases,
        overlay_files=overlay_files,
        ported_prs=ported_prs,
        ignored_prs=ignored_prs,
    )
    markdown = render_markdown_digest(report)

    if args.output_md:
        args.output_md.parent.mkdir(parents=True, exist_ok=True)
        args.output_md.write_text(markdown, encoding="utf-8")
    else:
        print(markdown)

    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(report_to_dict(report), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    issue_url = ""
    if args.post_issue_repo and token and report.has_updates:
        try:
            issue_url = upsert_tracking_issue(args.post_issue_repo, markdown, token=token) or ""
        except Exception as exc:
            print(f"[upstream-watch] Tracking issue update skipped ({type(exc).__name__})", file=sys.stderr)

    if args.notify and report.has_updates:
        send_optional_notifications(report, digest_url=issue_url or args.digest_url)

    if args.update_state and head_sha and (report.total_commits > 0 or report.new_releases):
        updated_state = dict(state)
        updated_state["last_checked_sha"] = head_sha
        updated_state["last_checked_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if report.new_releases:
            updated_state["last_seen_release"] = report.new_releases[0].tag_name
        save_state(args.state, updated_state)

    if args.github_output:
        outputs = {
            "has_updates": "true" if report.has_updates else "false",
            "actionable_count": str(report.actionable_count),
            "recommended_count": str(len(report.recommended)),
            "evaluate_count": str(len(report.evaluate)),
            "new_release_count": str(len(report.new_releases)),
            "head_sha": head_sha,
            "issue_url": issue_url,
        }
        with args.github_output.open("a", encoding="utf-8") as fh:
            for key, value in outputs.items():
                fh.write(f"{key}={value}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
