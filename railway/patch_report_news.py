"""Wire the report evidence helper into the pinned DSA v3.35 history service."""

import argparse
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    source = args.source.read_text(encoding="utf-8")
    anchor = "from src.services.run_diagnostics import build_run_diagnostic_summary\n"
    original = "            return self.get_news_intel(query_id=record.query_id, limit=limit)\n"
    replacement = (
        "            original = self.get_news_intel(query_id=record.query_id, limit=limit)\n"
        "            return merge_report_news(record, original, limit)\n"
    )
    footer = '        # ========== 底部 ==========\n'
    markdown_sources = r'''        source_links = []
        for item in merge_report_news(record, [], limit=8):
            if not item["url"]:
                continue
            title = " ".join(item["title"].split())
            title = re.sub(r"([\\`*_\[\]<>])", r"\\\1", title)
            url = item["url"].replace("<", "%3C").replace(">", "%3E")
            source_links.append(f"- [{title}](<{url}>)")
        if source_links:
            source_heading = _label("News sources", "相关新闻来源", "관련 뉴스 출처")
            report_lines.extend([f"### {source_heading}", "", *source_links, ""])

'''
    if source.count(anchor) != 1 or source.count(original) != 2 or source.count(footer) != 1:
        raise SystemExit("The pinned DSA history news integration has changed")

    patched = source.replace(anchor, anchor + "from src.services.report_news import merge_report_news\n", 1)
    patched = patched.replace(original, replacement)
    patched = patched.replace(footer, markdown_sources + footer, 1)
    compile(patched, str(args.source), "exec")
    args.output.write_text(patched, encoding="utf-8")


if __name__ == "__main__":
    main()
