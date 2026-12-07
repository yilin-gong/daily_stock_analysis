# -*- coding: utf-8 -*-
"""Agent 运行期实际消费的新闻证据计数。

empty-news disclosure 必须反映「本次分析真正用到的新闻证据」。Agent 模式下情报
由 Agent 自己调用搜索工具取得，因此计数和报告历史的查询归属都来自这些工具的真实返回。

用法：pipeline 在 `executor.run()` 前后开启并读取作用域；搜索工具在返回结果时
记录本次真正交给 Agent 的条数。工具在 ThreadPoolExecutor 中执行，
`src/agent/runner.py` 通过 `contextvars.copy_context()` 提交任务，因此 ContextVar
中的**可变**累加器在工作线程与父线程之间是同一个对象，工具线程里的累加对
pipeline 可见。请勿把它换成保存不可变值的 ContextVar，那样父线程读不到。
"""

from __future__ import annotations

import logging
import threading
from contextvars import ContextVar, Token
from typing import Any, Optional

logger = logging.getLogger(__name__)


class NewsEvidenceAccumulator:
    """线程安全地累计 Agent 本次分析实际消费的新闻条数。"""

    def __init__(self, *, query_context: Optional[dict[str, str]] = None) -> None:
        self._lock = threading.Lock()
        self._total = 0
        self._responses: dict[str, list[Any]] = {}
        self.query_context = dict(query_context) if query_context else None

    def record(self, count: int) -> None:
        """记录一次搜索工具真实返回的条数；零命中也必须记录（记 0）。"""
        try:
            value = int(count)
        except (TypeError, ValueError):
            value = 0
        if value < 0:
            value = 0
        with self._lock:
            self._total += value

    @property
    def total(self) -> int:
        with self._lock:
            return self._total

    def record_response(self, code: str, response: Any) -> None:
        """Keep the current run's typed results for a bounded report evidence section."""
        key = _stock_key(code)
        if not key or not getattr(response, "success", False) or not getattr(response, "results", ()):
            return
        with self._lock:
            responses = self._responses.setdefault(key, [])
            if len(responses) < 12:
                responses.append(response)

    def responses_for(self, code: str) -> tuple[Any, ...]:
        with self._lock:
            return tuple(self._responses.get(_stock_key(code), ()))

    def resolve(self, *, search_available: bool) -> Optional[int]:
        """收敛成 `news_result_count` 的三态语义。

        - 搜索渠道不可用：`None`，即未执行检索，披露「未配置搜索渠道」。
        - 渠道可用：从 `0` 起步，Agent 调用工具拿到多少算多少。

        渠道可用但 Agent 一次都没搜的情况刻意归入 `0` 而不是 `None`：此时报告
        确实没有新闻证据，但「未配置搜索渠道」是与事实相反的解释，而「未获取到
        可用的新闻面数据」在这两种子情形下都成立。
        """
        if not search_available:
            return None
        return self.total


_CURRENT_ACCUMULATOR: ContextVar[Optional[NewsEvidenceAccumulator]] = ContextVar(
    "news_evidence_accumulator",
    default=None,
)


def activate_news_evidence_scope(*, query_context: Optional[dict[str, str]] = None) -> Token:
    """开启一次 Agent 运行的证据作用域，返回重置令牌。"""
    return _CURRENT_ACCUMULATOR.set(NewsEvidenceAccumulator(query_context=query_context))


def get_current_news_evidence() -> Optional[NewsEvidenceAccumulator]:
    return _CURRENT_ACCUMULATOR.get()


def reset_news_evidence_scope(token: Optional[Token]) -> None:
    if token is None:
        return
    try:
        _CURRENT_ACCUMULATOR.reset(token)
    except Exception as exc:  # pragma: no cover - 防御性 fail-open
        logger.warning("news evidence scope reset failed: %s", exc)


def record_news_evidence(count: int) -> None:
    """供 Agent 搜索工具调用。

    没有活动作用域时静默忽略：非 Agent 路径自己直接维护计数，工具也可能在
    Agent 分析之外被调用（例如报告页的后续资讯检索），那些都不应影响本次分析的
    披露判定。
    """
    accumulator = _CURRENT_ACCUMULATOR.get()
    if accumulator is None:
        return
    accumulator.record(count)


def _stock_key(code: str) -> str:
    return code.strip().upper().removesuffix(".US").replace("-", ".").replace("_", ".") if isinstance(code, str) else ""


def record_news_response(code: str, response: Any) -> None:
    accumulator = _CURRENT_ACCUMULATOR.get()
    if accumulator is not None:
        accumulator.record_response(code, response)
