"""Wire the report evidence helper into the pinned DSA v3.35 history service."""

import argparse
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    source = args.source.read_text(encoding="utf-8")
    anchor = "from src.services.report_news_evidence import merge_report_news"
    footer = '        # ========== 底部 ==========\n'
    markdown_sources = r'''        source_links = []
        for item in merge_report_news(record, [], limit=8):
            if not item["url"]:
                continue
            title = " ".join(item["title"].split())
            title = re.sub(r"([\\`*_\[\]<>])", r"\\\1", title)
            url = item["url"].replace("<", "%3C").replace(">", "%3E")
            caveat = _label(
                "Link opened; issuer and publication date unverified",
                "链接已打开，发行人与发布日期待核实",
                "링크를 열었으며 발행 기업과 게시 날짜는 확인되지 않았습니다",
            ) if item.get("verification") == "link_only" else ""
            source_links.append(f"- [{title}](<{url}>)" + (f" — {caveat}" if caveat else ""))
        if source_links:
            source_heading = _label("News sources", "相关新闻来源", "관련 뉴스 출처")
            report_lines.extend([f"### {source_heading}", "", *source_links, ""])

'''
    if source.count(anchor) != 1 or source.count(footer) != 1:
        raise SystemExit("The pinned DSA history news integration has changed")

    patched = source.replace(footer, markdown_sources + footer, 1)
    compile(patched, str(args.source), "exec")
    args.output.write_text(patched, encoding="utf-8")


if __name__ == "__main__":
    main()
