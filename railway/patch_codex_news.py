"""Wire Codex report evidence into the pinned pipeline and JSONL CLI runner."""

import argparse
from pathlib import Path


_NEWS_MERGE = '''\
        yahoo_context = None
        if scheduled_news_search_only() and not (has_ticker_news or symbol_links):
            yahoo_context = get_yahoo_issuer_news_context(
                self.config, code=code, stock_name=stock_name, market=market,
            )
        return combine_report_news_context(
            (finnhub_context, "Finnhub"),
            (saved_context, "Local intelligence"),
            (yahoo_context, "Yahoo Finance RSS"),
        )
'''

_CODEX_FALLBACK = '''\
        web_context = None
        if market == "us" and not (has_ticker_news or symbol_links or finnhub_context):
            from src.services.codex_news import get_report_news_context

            web_context = get_report_news_context(
                self.config, code=code, market=market, stock_name=stock_name, saved_context=saved_context,
            )
        yahoo_context = None
        if (
            scheduled_news_search_only() and not (has_ticker_news or symbol_links)
            and not report_news_context_for_analysis(web_context)
        ):
            yahoo_context = get_yahoo_issuer_news_context(
                self.config, code=code, stock_name=stock_name, market=market,
            )
        return combine_report_news_context(
            (finnhub_context, "Finnhub"),
            (saved_context, "Local intelligence"),
            (web_context, "Codex Web"),
            (yahoo_context, "Yahoo Finance RSS"),
        )
'''

_LEGACY_NEWS_ANCHOR = '''\
        """Gather sources before the legacy report's shared formatting and persistence."""
'''

_AGENT_NEWS_ANCHOR = '''\
        """Use Finnhub only when existing sources have no linked company news."""
'''

_AGENT_WINDOW_NEWS = '''\
        if news_window is not None and market == "us":
            from src.services.codex_news import get_windowed_report_news

            saved_context = self._load_persisted_intelligence_context(code=code, stock_name=stock_name, market=market)
            _, context, sources = get_windowed_report_news(
                self.config, code=code, stock_name=stock_name, window=news_window,
                saved_context=saved_context, db_manager=self.db, already_qualified=has_ticker_news,
            )
            return context, sources
'''

_LEGACY_NEWS_PRIORITY = '''\
        symbol = code.strip().upper().removesuffix(".US").replace("-", ".")
        if market == "us" and not is_index and is_us_stock_code(symbol):
            if news_window is not None:
                from src.services.codex_news import get_windowed_report_news

                saved_context = self._load_persisted_intelligence_context(code=code, stock_name=stock_name, market=market)
                return get_windowed_report_news(
                    self.config, code=code, stock_name=stock_name, window=news_window,
                    saved_context=saved_context, db_manager=self.db,
                    search_service=self.search_service if search_available else None,
                )
            from src.services.codex_news import get_report_news_context

            symbol_links: set[str] = set()
            saved_context = self._load_persisted_intelligence_context(
                code=code, stock_name=stock_name, market=market, symbol_links=symbol_links,
            )
            web_context = None
            finnhub_context = None
            yahoo_context = None
            intel_results = None
            if not symbol_links:
                web_context = get_report_news_context(
                    self.config, code=code, market=market, stock_name=stock_name, saved_context=saved_context,
                )
                if not report_news_context_for_analysis(web_context):
                    if scheduled_news_search_only():
                        yahoo_context = get_yahoo_issuer_news_context(
                            self.config, code=code, stock_name=stock_name, market=market,
                        )
                        if not yahoo_context and search_available:
                            public = self.search_service.search_stock_news(
                                symbol, stock_name, max_results=3, _after_codex=True,
                            )
                            intel_results = {"latest_news": public}
                    else:
                        finnhub_context = get_finnhub_company_news_context(self.config, code=code, market=market)
                # A screened opened link still gives the reader a source to
                # inspect, so it can save credits without entering the prompt.
                if not scheduled_news_search_only() and not (web_context or finnhub_context) and search_available:
                    fallback = self.search_service.search_report_tavily_fallback(symbol, stock_name)
                    if fallback is not None:
                        intel_results = {"latest_news": fallback}
            context, sources = combine_report_news_context(
                (finnhub_context, "Finnhub"),
                (saved_context, "Local intelligence"),
                (web_context, "Codex Web"),
                (yahoo_context, "Yahoo Finance RSS"),
            )
            return intel_results, context, sources
'''

_CAPTURE_NEWS_URLS = '''\
def _capture_codex_news_urls(stdout: str, observed_urls: set[str]) -> None:
    """Read the opened URLs without retaining queries or the JSONL transcript."""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict) or event.get("type") != "item.completed":
            continue
        item = event.get("item")
        if not isinstance(item, dict) or item.get("type") != "web_search":
            continue
        action = item.get("action")
        if not isinstance(action, dict) or action.get("type") not in ("open_page", "find_in_page"):
            continue
        url = action.get("url")
        if isinstance(url, str) and 0 < len(url) <= 2048:
            observed_urls.add(url)
            if len(observed_urls) >= 64:
                break


'''


def _replace_checked(source: str, original: str, replacement: str, count: int = 1) -> str:
    if source.count(original) != count:
        raise ValueError(f"The pinned report news integration has changed near {original.splitlines()[0]!r}")
    return source.replace(original, replacement, count)


def patch_pipeline(source: str) -> str:
    source = _replace_checked(source, _NEWS_MERGE, _CODEX_FALLBACK)
    source = _replace_checked(source, _AGENT_NEWS_ANCHOR, _AGENT_NEWS_ANCHOR + _AGENT_WINDOW_NEWS)
    return _replace_checked(source, _LEGACY_NEWS_ANCHOR, _LEGACY_NEWS_ANCHOR + _LEGACY_NEWS_PRIORITY)


def patch_local_cli(source: str) -> str:
    usage_patch_anchor = "                    if capture_codex_usage:\n                        codex_json_stdout, stdout = stdout, \"\"\n"
    if source.count(usage_patch_anchor) != 1:
        raise ValueError("Apply the pinned Codex usage patch before adding report news")

    backend_class = "class LocalCliGenerationBackend(GenerationBackend):\n"
    source = _replace_checked(source, backend_class, _CAPTURE_NEWS_URLS + backend_class)
    anchor = "        self._emit_progress(stream_progress_callback, 2)\n        if response_validator is not None:\n"
    return _replace_checked(source, anchor, '''\
        observed_news_urls = (audit_context or {}).get("codex_news_observed_urls")
        if isinstance(observed_news_urls, set) and capture_codex_usage:
            _capture_codex_news_urls(codex_json_stdout, observed_news_urls)

''' + anchor)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pipeline_source", type=Path)
    parser.add_argument("pipeline_output", type=Path)
    parser.add_argument("local_cli_source", type=Path)
    parser.add_argument("local_cli_output", type=Path)
    args = parser.parse_args()
    pipeline = patch_pipeline(args.pipeline_source.read_text(encoding="utf-8"))
    local_cli = patch_local_cli(args.local_cli_source.read_text(encoding="utf-8"))
    compile(pipeline, str(args.pipeline_output), "exec")
    compile(local_cli, str(args.local_cli_output), "exec")
    args.pipeline_output.write_text(pipeline, encoding="utf-8")
    args.local_cli_output.write_text(local_cli, encoding="utf-8")


if __name__ == "__main__":
    main()
