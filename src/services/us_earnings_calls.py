"""Public, date-checked material and bounded summaries for a U.S. earnings call."""

from __future__ import annotations

import json
import re
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import time
from typing import TYPE_CHECKING
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from lxml import etree

from data_provider.us_index_mapping import is_us_stock_code
from src.services.us_earnings_calendar import _CalendarFetchError, _cache_path, _fetch_calendar_json, earnings_symbol
from src.services.us_public_earnings import claim_earnings_refresh, read_earnings_observations, write_earnings_observations
from src.services.us_public_call_materials import get_us_public_call_material

if TYPE_CHECKING:
    from src.config import Config

_NY = ZoneInfo("America/New_York")
_YAHOO = "https://finance.yahoo.com"
_ALPHA = "https://www.alphavantage.co/query"
_DAY = 86400
_AVAILABLE_TTL = 365 * _DAY
_UNAVAILABLE_TTL = 30 * 60
_SNAPSHOT_REFRESH_TTL = 6 * 3600
_SNAPSHOTS = Path(__file__).with_name("us_earnings_call_snapshots.json")
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="earnings-call")
_LOCK = Lock()
_JOBS: dict[tuple, Future] = {}
_SYMBOL = re.compile(r"[A-Z][A-Z0-9]{0,5}(?:\.[A-Z])?")
_YAHOO_TIME = re.compile(r"([A-Z][a-z]{2} \d{1,2}, \d{4}, \d{1,2}:\d{2} [AP]M) (EDT|EST)")
_SECTION = re.compile(r"^(?:questions?\s+(?:and|&)\s+answers?|Q\s*&\s*A)(?:\s+(?:session|section))?$", re.I)
_QA_CUE = re.compile(
    r"(?:open (?:the (?:line|floor)s? )?(?:it )?up for questions|"
    r"(?:begin|start|move to|open) (?:with |the |our )?(?:question(?:s|[ -]and[ -]answer)|Q\s*(?:and|&)\s*A)|"
    r"(?:first|next) question (?:comes|is|will come) from|instructions? (?:for|to) (?:ask|register) a question)", re.I,
)
_CALL_END = re.compile(r"\b(?:conclude(?:s)?|end) (?:today.s|our|the) (?:conference|call|program)\b|"
                       r"\b(?:conference|call) has (?:now )?(?:ended|concluded)\b", re.I)
_NOISE = re.compile(r"forward.looking statements?|actual results (?:may|could) differ|safe harbor|"
                    r"thank you for (?:joining|standing by)|on a listen.only|does conclude today", re.I)
_ROLE = re.compile(r"\b(?:CEO|CFO|COO|CTO|CPO|president|officer|chairman|founder|controller|treasurer)\b", re.I)
_ANALYST = re.compile(r"\banalyst\b|\b(?:Morgan Stanley|Goldman Sachs|JPMorgan|BofA|UBS|Bernstein|Citi|Barclays|Wells Fargo)\b", re.I)
_GUIDANCE = re.compile(r"\b(?:we expect|is expected to be|we anticipate|we forecast|we project|we guide|guidance|outlook)\b", re.I)
_RESULTS = re.compile(r"\b(?:revenue|sales|earnings per share|EPS|margin|free cash flow|net income|operating income)\b", re.I)
_AMOUNT = re.compile(r"(?:[$€£]|EUR\s+)\d[\d,.]*(?:\s+(?:million|billion|trillion))?|\d+(?:\.\d+)?%", re.I)
_METRICS = {
    "total company revenue": "公司整体营收", "total revenue": "总营收", "net income": "净利润",
    "operating income": "营业利润", "free cash flow": "自由现金流",
    "diluted earnings per share": "摊薄每股收益", "diluted eps": "摊薄每股收益", "earnings per share": "每股收益",
    "gross margin": "毛利率", "capital expenditures": "资本支出", "capital spending": "资本支出",
    "microsoft cloud revenue": "Microsoft Cloud 营收", "google cloud revenue": "Google Cloud 营收",
    "aws revenue": "AWS 营收", "data center revenue": "数据中心营收", "services revenue": "服务业务营收",
}
_TOPICS = (
    (r"\b(?:capital expenditures?|capital spending|capex)\b", "capital spending", "资本支出"),
    (r"\b(?:supply constraints?|supply capacity|capacity constraints?|supply chain)\b", "supply or capacity", "供应或产能"),
    (r"\b(?:gross margins?|operating margins?|profitability)\b", "margins and profitability", "利润率"),
    (r"\b(?:artificial intelligence|AI infrastructure|generative AI|AI demand|AI investments?)\b", "AI", "人工智能"),
    (r"\b(?:pricing|tariffs?|cost of (?:goods|revenue)|unit costs?)\b", "pricing or costs", "定价或成本"),
    (r"\b(?:demand|backlog|orders)\b", "demand or orders", "需求或订单"),
    (r"\b(?:share repurchases?|buybacks?|dividends?)\b", "shareholder returns", "股东回报"),
    (r"\b(?:currency|foreign exchange)\b", "currency effects", "汇率影响"),
)
_TOPIC_PATTERNS = tuple((re.compile(pattern, re.I), en, zh) for pattern, en, zh in _TOPICS)
_METRIC = "|".join(map(re.escape, sorted(_METRICS, key=len, reverse=True)))
_NUMBER = r"\$[0-9][\d,]*(?:\.\d+)?(?: million| billion| trillion)?|\d+(?:\.\d+)?%"
_REPORTED = re.compile(
    rf"^(?:in (?:the |our )?(?:first|second|third|fourth) quarter,\s+)?(?:our |total )?"
    rf"(?P<metric>{_METRIC}) (?:was|were|reached|totaled|came in at|of) (?P<value>{_NUMBER})(?=[\s,.!?;]|$)", re.I,
)
_RANGE = re.compile(
    rf"^we expect (?:our )?(?P<metric>{_METRIC}) (?:to be |to range )?(?:in the range of |between |of )?"
    rf"(?P<low>{_NUMBER})(?:\s*(?:to|and|[–-])\s*(?P<high>{_NUMBER}))?(?=[\s,.!?;]|$)", re.I,
)
_BAD_FACT = re.compile(r"\b(?:not|except|excluding|unless|adjusted|non-GAAP|constant currency|at least|plus or minus|"
                       r"at most|approximately|roughly|or less|or more|as much|as little|pro forma|"
                       r"if|assuming|subject to|condition(?:al)?|depends? on|provided that|pending)\b|[±]", re.I)
_PRIOR = re.compile(r"\b(?:prior[- ](?:year|quarter)|previous (?:fiscal )?(?:year|quarter)|last (?:fiscal )?(?:year|quarter)|"
                    r"year[- ]ago (?:period|quarter)|before (?:the|our) (?:acquisition|merger))\b", re.I)
_FUTURE_PERIOD = re.compile(
    r"\b(?:next quarter|(?:the )?(?:first|second|third|fourth|current|upcoming) (?:fiscal )?quarter|"
    r"(?:fiscal|calendar) (?:year )?20\d{2}|(?:the )?(?:coming|full) (?:fiscal )?year|(?:the )?(?:March|June|September|December) quarter)\b", re.I,
)
_REVENUE_GROWTH_GUIDANCE = re.compile(
    rf"^we expect (?:our )?(?P<period>{_FUTURE_PERIOD.pattern}) (?P<metric>total company revenue|revenue) to grow "
    r"(?:between )?(?P<low>\d+(?:\.\d+)?%)(?:\s+(?:to|and)\s+(?P<high>\d+(?:\.\d+)?%))? "
    r"(?:year-over-year|year over year)(?=[,.!?; ]|$)", re.I,
)
_ANNUAL_GROWTH_GUIDANCE = re.compile(
    r"^we expect (?:to grow revenue by|revenue to grow) (?P<approx>approximately )?(?P<growth>\d+(?:\.\d+)?%) "
    r"(?:by |in |for )(?P<period>fiscal (?:year )?20\d{2})\.?$", re.I,
)
_RAISED_GROWTH_GUIDANCE = re.compile(
    r"^we expect revenue to grow (?P<approx>approximately )?(?P<new>\d+(?:\.\d+)?%) year-over-year, "
    r"up from (?P<old>\d+(?:\.\d+)?%), and off what is now a higher fiscal (?P<base>20\d{2}) base\.?$", re.I,
)
_REPORTED_REVENUE_GROWTH = re.compile(
    rf"^(?:we delivered (?:another |a )?(?:strong|record) quarter with total revenue growing|total revenue grew) "
    rf"(?P<growth>\d+(?:\.\d+)?%) year[- ]on[- ]year to (?P<total>{_NUMBER})\.?$", re.I,
)
_REVENUE_GUIDANCE_RANGE = re.compile(
    rf"^for Q(?P<quarter>[1-4]), we expect (?:total )?revenue (?:of|to be) (?P<mid>{_NUMBER}),? "
    rf"plus or minus (?P<width>{_NUMBER})\.?$", re.I,
)
_SUPPLY_OUTLOOK = re.compile(r"^this is a supply[- ]constrained outlook\.?$", re.I)
_NEXT_GUIDANCE_CONDITION = re.compile(
    r"^(?:this|that|the |our )[^.!?]{0,80}\b(?:assum\w*|depend\w* on|subject to|condition\w*|conting\w*|"
    r"constrain\w*|presum\w*|regulat\w*|pending)\b", re.I,
)


@dataclass(frozen=True)
class _Turn:
    speaker: str
    role: str
    text: str


@dataclass(frozen=True)
class _Material:
    call_date: date
    call_at: datetime | None
    published_at: datetime | None
    source_url: str
    source_label: str
    source_kind: str
    turns: tuple[_Turn, ...]
    call_date_source_url: str | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _clean(value: object, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _aware(raw: object) -> datetime | None:
    if isinstance(raw, str):
        try:
            raw = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    return raw if isinstance(raw, datetime) and raw.utcoffset() is not None else None


def _safe_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return bool(parts.scheme == "https" and parts.hostname and parts.path and not parts.username
                    and not parts.password and parts.port in (None, 443))
    except (TypeError, ValueError):
        return False


def _page(url: str):
    try:
        from curl_cffi import requests
    except ImportError:
        return None

    try:
        with requests.Session(impersonate="chrome") as session:
            with closing(session.get(url, stream=True, timeout=5, allow_redirects=False)) as response:
                if response.status_code != 200 or "text/html" not in response.headers.get("Content-Type", ""):
                    return None
                body = bytearray()
                for chunk in response.iter_content(chunk_size=16384):
                    body.extend(chunk)
                    if len(body) > 3 * 1024 * 1024:
                        return None
                return etree.HTML(body, parser=etree.HTMLParser(encoding="utf-8", no_network=True))
    except (OSError, ValueError, etree.LxmlError, requests.RequestsError):
        return None


def _classes(name: str) -> str:
    return f'contains(concat(" ", normalize-space(@class), " "), " {name} ")'


def _yahoo_path(root, symbol: str, year: int, quarter: int) -> str | None:
    if root is None:
        return None
    expected = rf"/quote/{re.escape(symbol)}/earnings/{re.escape(symbol)}-Q{quarter}-{year}-earnings_call-\d{{1,12}}\.html"
    title = re.compile(rf"{re.escape(symbol)} Q{quarter} FY{year} earnings call transcript", re.I)
    paths = {path for anchor in root.xpath("//a[@href and @title]")
             if (path := anchor.get("href")) and re.fullmatch(expected, path) and title.fullmatch(anchor.get("title").strip())}
    return paths.pop() if len(paths) == 1 else None


def _yahoo_material(root, symbol: str, year: int, quarter: int, url: str) -> _Material | None:
    if root is None:
        return None
    title = re.compile(rf"\({re.escape(symbol)}\) Q{quarter} FY{year} earnings call transcript$", re.I)
    headings = [item for item in root.xpath("//h1") if title.search(_clean(" ".join(item.itertext()), 250))]
    if len(headings) != 1:
        return None
    header = headings[0].getparent()
    authors = header.xpath(f'.//div[{_classes("author")}]')
    if len(authors) != 1 or not any(_clean(" ".join(a.itertext()), 80) == "Powered by Quartr" for a in authors[0].xpath("./a")):
        return None
    clocks = [_YAHOO_TIME.fullmatch(_clean(" ".join(value.itertext()), 80)) for value in authors[0].xpath("./span")]
    stamps = [clock for clock in clocks if clock]
    if len(stamps) != 1:
        return None
    clock, zone = stamps[0].groups()
    try:
        call_at = datetime.strptime(clock, "%b %d, %Y, %I:%M %p").replace(tzinfo=_NY)
    except ValueError:
        return None
    if call_at.tzname() != zone:
        return None
    turns = []
    nodes = header.getparent().xpath(f'./div[{_classes("items")}]/div[{_classes("item")}]')
    for node in nodes[:300]:
        names = node.xpath(f'.//div[{_classes("speakerInfo")}]/span[1]/text()')
        roles = node.xpath(f'.//div[{_classes("speakerDesc")}]/span[1]/text()')
        words = node.xpath("./p//text()")
        if names and words:
            turns.append(_Turn(_clean(names[0], 100), _clean(roles[0], 120) if roles else "", _clean(" ".join(words), 5000)))
    completed = any(turn.speaker.lower() == "operator" and _CALL_END.search(turn.text) for turn in turns[-6:])
    kind = "full_transcript" if completed else "prepared_remarks"
    return _Material(call_at.date(), call_at, None, url, "Yahoo Finance / Quartr", kind,
                     tuple(turns) if len(turns) >= 3 else (), url)


def _find_yahoo(symbol: str, year: int, quarter: int) -> _Material | None:
    yahoo_symbol = symbol.replace(".", "-")
    archive = _page(f"{_YAHOO}/quote/{quote(yahoo_symbol, safe='-')}/earnings-calls/")
    path = _yahoo_path(archive, yahoo_symbol, year, quarter)
    return _yahoo_material(_page(_YAHOO + path), yahoo_symbol, year, quarter, _YAHOO + path) if path else None


def _pdf_turns(text: str) -> tuple[_Turn, ...]:
    lines = [line.strip() for line in text.splitlines()[:2500] if line.strip()]
    body_heading = next((index for index, line in enumerate(lines)
                         if line.casefold() in {"management discussion section", "presentation"}), None)
    if body_heading is None:
        return ()
    turns = []
    words = []
    speaker, role = "", ""
    person = r"[A-Z][\w.’'\-]+(?:\s+[A-Z][\w.’'\-]+){1,4}"
    for index, line in enumerate(lines[body_heading + 1:], body_heading + 1):
        if re.fullmatch(r"[.\s]+|Corrected Transcript|Q[1-4] 20\d{2} Earnings Call|\d{1,2}-[A-Za-z]{3}-20\d{2}", line):
            continue
        question_heading = _SECTION.fullmatch(line)
        named = re.fullmatch(rf"(?:([QA])\s*-\s*)?({person})\s+\{{BIO [^}}]+\}}", line)
        role_line = lines[index + 1] if index + 1 < len(lines) else ""
        has_role = re.fullmatch(person, line) and role_line.endswith(("NVIDIA Corp.", "NVIDIA Corp. A", "Arm Holdings Plc",
                                                                       "Arm Holdings Plc A", "LLC Q", "Inc. Q"))
        operator = re.fullmatch(r"Operator(?::\s*(.+))?", line)
        if question_heading or named or has_role or operator:
            if words:
                turns.append(_Turn(speaker, role, " ".join(words)))
            words = []
        if question_heading:
            turns.append(_Turn("", "", line))
        elif named:
            speaker = named[2]
            role = {"Q": "Analyst", "A": "Company answer", None: ""}[named[1]]
        elif has_role:
            speaker, role = line, role_line
        elif operator:
            speaker, role = "Operator", ""
            if operator[1]:
                words.append(operator[1])
        elif line != role and speaker:
            words.append(line)
    if words:
        turns.append(_Turn(speaker, role, " ".join(words)))
    return tuple(_Turn(turn.speaker, turn.role, re.sub(r"\bsupply\s*-\s*constrained\b", "supply-constrained",
        re.sub(r"\b(year|quarter)\s*-\s*over\s*-\s*\1\b", r"\1-over-\1", turn.text, flags=re.I), flags=re.I))
        for turn in turns)


def _official_turns(text: str) -> tuple[_Turn, ...]:
    turns = []
    speaker = ""
    for line in text.splitlines()[:2500]:
        line = _clean(line, 5000)
        if not line:
            continue
        named = re.match(r"^([A-Za-zÀ-ÖØ-öø-ÿ][\w .,’'\-]{1,90}):\s*(.*)$", line)
        if _SECTION.fullmatch(line):
            turns.append(_Turn("", "", line))
        elif named and (len(named[1].split(",", 1)[0].split()) <= 5):
            speaker = named[1].split(",", 1)[0]
            if named[2]:
                turns.append(_Turn(speaker, "", named[2]))
        else:
            turns.append(_Turn(speaker, "", line))
    return tuple(turns)


def _from_official(symbol, year, quarter, call_date, now) -> _Material | None:
    material = get_us_public_call_material(symbol, call_date, as_of=now, fiscal_year=year, fiscal_quarter=quarter)
    if not material or (material.fiscal_year, material.fiscal_quarter) != (year, quarter):
        return None
    source_kind = {"transcript": "full_transcript", "prepared_remarks": "prepared_remarks"}.get(material.content_kind)
    if not source_kind:
        return None
    turns = _pdf_turns(material.text) if material.symbol == "ARM" or urlsplit(material.source_url).path.lower().endswith(".pdf") else ()
    return _Material(material.call_date, material.call_at, material.published_at, material.source_url,
                     material.source_label, source_kind, turns or _official_turns(material.text),
                     material.call_date_source_url or material.source_url)


def _fetch_alpha(symbol, year, quarter, key, dated: _Material) -> _Material | None:
    code = f"{year}Q{quarter}"
    data = _fetch_calendar_json(_ALPHA, {"function": "EARNINGS_CALL_TRANSCRIPT", "symbol": symbol, "quarter": code, "apikey": key},
                                {"Accept": "application/json"})
    if data.get("symbol") != symbol or data.get("quarter") != code:
        return None
    lines = data.get("transcript")
    if not isinstance(lines, list):
        return None
    turns = tuple(_Turn(_clean(line.get("speaker"), 100), _clean(line.get("title"), 120), _clean(line.get("content"), 5000))
                  for line in lines[:300] if isinstance(line, dict) and isinstance(line.get("content"), str))
    return _Material(dated.call_date, dated.call_at, None, "https://www.alphavantage.co/documentation/#earnings-call-transcript",
                     "Alpha Vantage", "full_transcript", turns, dated.call_date_source_url)


def _sections(turns: tuple[_Turn, ...]) -> tuple[list[_Turn], list[_Turn]]:
    prepared, answers = [], []
    qa = False
    management = {turn.speaker.lower() for turn in turns if turn.speaker
                  and (_ROLE.search(turn.role) or turn.role == "Company answer")}
    for turn in turns:
        operator = turn.speaker.lower() in {"operator", "conference operator"}
        analyst = _ANALYST.search(turn.role)
        if _SECTION.fullmatch(turn.text) or (operator and _QA_CUE.search(turn.text)) or (analyst and "?" in turn.text):
            qa = True
            management.update(t.speaker.lower() for t in prepared if t.speaker)
            continue
        if not turn.text or operator or analyst:
            continue
        if qa:
            if turn.speaker and turn.speaker.lower() in management and len(turn.text.split()) >= 12:
                answers.append(turn)
        else:
            prepared.append(turn)
    return prepared, answers


def _sentences(turns: list[_Turn]):
    for turn in turns:
        for sentence in _split_sentences(turn.text):
            if _substantive(sentence):
                yield turn.speaker or None, sentence


def _split_sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.!?])\s+(?=[A-Z])", text)


def _substantive(sentence: str) -> bool:
    return 8 <= len(sentence.split()) <= 65 and not _NOISE.search(sentence) and not sentence.endswith("?")


def _currency_zh(value: str) -> str:
    if not value.startswith("$"):
        return value
    match = re.fullmatch(r"\$([\d,.]+)(?: (million|billion|trillion))?", value, re.I)
    if not match:
        return value
    amount, unit = match.groups()
    suffix = {None: "", "million": "M", "billion": "B", "trillion": "T"}[unit.lower() if unit else None]
    return f"${amount}{suffix}"


def _period_zh(period: str) -> str:
    month = re.fullmatch(r"(?:the )?(March|June|September|December) quarter", period, re.I)
    if month:
        return f"截至 { {'march': 3, 'june': 6, 'september': 9, 'december': 12}[month[1].lower()]} 月的财季"
    year = re.fullmatch(r"(fiscal|calendar) (?:year )?(20\d{2})", period, re.I)
    if year:
        return f" {year[2]} {'财年' if year[1].lower() == 'fiscal' else '历年'}"
    return (period.lower().removeprefix("the ").replace("next quarter", "下一财季").replace("upcoming", "下一")
            .replace("current", "当前").replace("first", "第一").replace("second", "第二").replace("third", "第三")
            .replace("fourth", "第四").replace("fiscal year ", "财年 ").replace("calendar year ", "历年 ")
            .replace("fiscal ", "财年 ").replace("calendar ", "历年 ").replace("coming", "下一")
            .replace("full", "全").replace(" fiscal", " 财").replace("quarter", "财季").replace("year", "年")
            .replace("march", "3 月").replace("june", "6 月").replace("september", "9 月").replace("december", "12 月"))


def _summary_item(category, speaker, text, *, text_zh=None, format="fact") -> dict:
    return {"category": category, "speaker": speaker, "text": text, "text_zh": text_zh, "format": format}


def _management_fact(speaker, sentence) -> dict | None:
    growth = _REPORTED_REVENUE_GROWTH.fullmatch(sentence)
    if growth and growth["total"].startswith("$"):
        percent, value = growth.groups()
        return _summary_item("management", speaker, f"Reported total revenue of {value}, up {percent} year over year.",
                             text_zh=f"管理层披露总营收为 {_currency_zh(value)}，同比增长 {percent}。")
    found = _REPORTED.search(sentence)
    if not found or _BAD_FACT.search(sentence) or _GUIDANCE.search(sentence) or _PRIOR.search(sentence):
        return None
    metric, value = found.groups()
    if value.endswith("%") != (metric.lower() == "gross margin"):
        return None
    trailing = sentence[found.end():]
    doubling = re.fullmatch(r"\s*,?\s*more than doubled year-over-year(?: as growth accelerated for the fourth consecutive quarter|"
                            r" and grew (?P<quarterly>\d+(?:\.\d+)?%) on a sequential basis)?\.?", trailing, re.I)
    if doubling:
        quarter_growth = doubling.group("quarterly")
        acceleration = "fourth consecutive quarter" in trailing.lower()
        en = f", and up {quarter_growth} from the previous quarter" if quarter_growth else (
            ", with growth accelerating for a fourth straight quarter" if acceleration else "")
        zh = f"、环比增长 {quarter_growth}" if quarter_growth else ("，增速连续第四个季度加快" if acceleration else "")
        return _summary_item("management", speaker, f"Reported {metric.lower()} of {value}, more than double a year earlier{en}.",
                             text_zh=f"管理层披露{_METRICS[metric.lower()]}为 {_currency_zh(value)}，为上年同期的两倍以上{zh}。")
    comparison = re.fullmatch(r"\s*,?\s*(?:(?:up|down|grew|increased|declined) \d+(?:\.\d+)?%|more than doubled) "
                              r"(?:year-over-year|year over year|sequentially|from a year ago)\.?", trailing, re.I)
    completed = re.fullmatch(r"[.!]?\s*", trailing)
    if not comparison and not completed:
        return None
    return _summary_item("management", speaker, f"Reported {metric.lower()} of {value}.",
                         text_zh=f"管理层披露{_METRICS[metric.lower()]}为 {_currency_zh(value)}。")


def _guidance_fact(speaker, sentence, following="") -> dict | None:
    supply_outlook = _SUPPLY_OUTLOOK.fullmatch(following)
    if not supply_outlook and _NEXT_GUIDANCE_CONDITION.search(following):
        return None
    en_following = " Management described the outlook as supply-constrained." if supply_outlook else ""
    zh_following = "管理层指出，这一展望受到供应限制。" if supply_outlook else ""
    explicit_range = _REVENUE_GUIDANCE_RANGE.fullmatch(sentence)
    if explicit_range and explicit_range["mid"].startswith("$") and explicit_range["width"].startswith("$"):
        quarter, midpoint, uncertainty = explicit_range.groups()
        return _summary_item("guidance", speaker, f"Management expects Q{quarter} revenue of {midpoint}, plus or minus {uncertainty}.{en_following}",
                             text_zh=f"管理层预计第 {quarter} 财季营收为 {_currency_zh(midpoint)}，上下浮动 {_currency_zh(uncertainty)}。{zh_following}")
    annual = _ANNUAL_GROWTH_GUIDANCE.fullmatch(sentence)
    if annual:
        approximate, growth, period = annual.groups()
        return _summary_item("guidance", speaker,
                             f"Management expects revenue growth of {'about ' if approximate else ''}{growth} in {period}.{en_following}",
                             text_zh=f"管理层预计{_period_zh(period)}营收增长{'约' if approximate else ''} {growth}。{zh_following}")
    raised = _RAISED_GROWTH_GUIDANCE.fullmatch(sentence)
    if raised:
        approximate, new, old, base = raised.groups()
        return _summary_item("guidance", speaker,
                             f"Management raised its year-over-year revenue growth outlook from {old} to {'about ' if approximate else ''}{new}, "
                             f"using a higher fiscal {base} comparison base.{en_following}",
                             text_zh=f"管理层将营收同比增速展望从 {old} 上调至{'约' if approximate else ''} {new}，"
                             f"较高的 {base} 财年业绩用作比较基数。{zh_following}")
    if _BAD_FACT.search(sentence):
        return None
    growth = _REVENUE_GROWTH_GUIDANCE.search(sentence)
    if growth:
        period, metric, low, high = growth.groups()
        trailing = sentence[growth.end():]
        supply = re.fullmatch(r", which reflects our best view of constrained supply\.?", trailing, re.I)
        if not supply and not re.fullmatch(r"[.!]?\s*", trailing):
            return None
        values = f"{low} to {high}" if high else low
        translated = f"{low}至{high}" if high else low
        en_qualifier = ", based on expected supply constraints" if supply else ""
        zh_qualifier = "，这一预测考虑了预计的供应限制" if supply else ""
        return _summary_item("guidance", speaker,
                             f"Management expects {metric.lower()} to rise {values} year over year in the {period}{en_qualifier}.{en_following}",
                             text_zh=f"管理层预计{_period_zh(period)}{_METRICS.get(metric.lower(), '营收')}同比增长 {translated}{zh_qualifier}。{zh_following}")
    found, period = _RANGE.search(sentence), _FUTURE_PERIOD.search(sentence)
    if not found or not period:
        return None
    metric, low, high = found.groups()
    if low.endswith("%") != (metric.lower() == "gross margin") or (high and high.endswith("%") != low.endswith("%")):
        return None
    trailing = sentence[found.end():]
    if not re.fullmatch(rf"\s+(?:for|in)\s+{re.escape(period[0])}[.!]?\s*", trailing, re.I):
        return None
    if high and (" " in high) != (" " in low):
        return None
    values = f"{low} to {high}" if high else low
    translated = f"{_currency_zh(low)}至{_currency_zh(high)}" if high else _currency_zh(low)
    return _summary_item("guidance", speaker, f"Management expects {metric.lower()} of {values} for {period[0]}.{en_following}",
                         text_zh=f"管理层预计{_period_zh(period[0])}{_METRICS[metric.lower()]}为 {translated}。{zh_following}")


def _summary(material: _Material) -> list[dict]:
    prepared, answers = _sections(material.turns)
    remarks = list(_sentences(prepared))
    results = [(speaker, sentence) for speaker, sentence in remarks if _RESULTS.search(sentence)
               and _AMOUNT.search(sentence) and not _GUIDANCE.search(sentence)]
    # A bare "revenue was" can refer to whichever segment the speaker just mentioned.
    results = [(speaker, sentence) for speaker, sentence in results
               if not re.match(r"^(?:our )?revenue (?:was|were|reached|totaled|came in at)\b", sentence, re.I)]
    management = next((fact for speaker, sentence in results if (fact := _management_fact(speaker, sentence))), None)
    guidance = None
    guidance_excerpts = []
    for turn in prepared:
        sentences = _split_sentences(turn.text)
        for index, sentence in enumerate(sentences):
            if not (_substantive(sentence) and _GUIDANCE.search(sentence) and _RESULTS.search(sentence) and _AMOUNT.search(sentence)):
                continue
            following = sentences[index + 1] if index + 1 < len(sentences) else ""
            guidance = guidance or _guidance_fact(turn.speaker or None, sentence, following)
            excerpt = f"{sentence} {following}" if _NEXT_GUIDANCE_CONDITION.search(following) else sentence
            guidance_excerpts.append((turn.speaker or None, excerpt))
    items = []
    excerpt_budget = 25
    for category, fact, sentences in (
        ("management", management, results),
        ("guidance", guidance, guidance_excerpts),
        ("qa", None, list(_sentences(answers)) if material.source_kind == "full_transcript" else []),
    ):
        if fact:
            items.append(fact)
            continue
        candidates = [(speaker, sentence) for speaker, sentence in sentences if _RESULTS.search(sentence) or any(
            pattern.search(sentence) for pattern, _, _ in _TOPIC_PATTERNS
        )]
        if category == "qa":
            candidates.sort(key=lambda item: (bool(_AMOUNT.search(item[1])), bool(_RESULTS.search(item[1]))), reverse=True)
        excerpt = next(((speaker, sentence) for speaker, sentence in candidates if len(sentence.split()) <= excerpt_budget), None)
        if excerpt:
            speaker, sentence = excerpt
            items.append(_summary_item(category, speaker, sentence, format="excerpt"))
            excerpt_budget -= len(sentence.split())
        elif category == "qa":
            for speaker, sentence in candidates:
                topics = [(en, zh) for pattern, en, zh in _TOPIC_PATTERNS if pattern.search(sentence)]
                if topics:
                    en, zh = topics[0]
                    items.append(_summary_item(category, speaker, f"Q&A topic — {en}.", text_zh=f"问答议题 · {zh}。"))
                    break
    return items


def _suitable(material: _Material, period_end: date, confirmed_day: date | None, now: datetime) -> bool:
    return bool(
        _safe_url(material.source_url) and period_end <= material.call_date <= now.astimezone(_NY).date()
        and (not confirmed_day or material.call_date == confirmed_day)
        and (material.call_at is None or (_aware(material.call_at) and material.call_at <= now
             and material.call_at.astimezone(_NY).date() == material.call_date))
        and (material.published_at is None or (_aware(material.published_at) and material.published_at <= now
             and material.published_at.astimezone(_NY).date() >= material.call_date
             and (material.call_at is None or material.published_at >= material.call_at)))
    )


def _alpha_budget(path, now: datetime) -> bool:
    if claim_earnings_refresh(path, "lease:earnings-call:alpha-pace", 180) is None:
        return False
    day = now.astimezone(_NY).date().isoformat()
    return any(claim_earnings_refresh(path, f"lease:earnings-call:alpha:{day}:{slot}", 2 * _DAY) for slot in range(5))


@lru_cache(maxsize=1)
def _bundled_snapshots() -> tuple[dict, ...]:
    try:
        with _SNAPSHOTS.open("rb") as source:
            blob = source.read(128 * 1024 + 1)
        if len(blob) > 128 * 1024:
            return ()
        data = json.loads(blob)
        if isinstance(data, dict) and data.get("schema_version") == 1 and isinstance(data.get("rows"), list):
            return tuple(item for item in data["rows"][:100] if isinstance(item, dict))
    except (OSError, ValueError, RecursionError):
        pass
    return ()


def _snapshot_url(url: str, symbol: str, year: int, quarter: int, *, date_reference: bool = False) -> bool:
    if not isinstance(url, str) or not _safe_url(url):
        return False
    parsed = urlsplit(url)
    if parsed.query or parsed.fragment:
        return False
    yahoo = re.escape(symbol.replace(".", "-"))
    paths = {
        "finance.yahoo.com": rf"/quote/{yahoo}/earnings/{yahoo}-Q{quarter}-{year}-earnings_call-\d{{1,12}}\.html",
    }
    if symbol == "NVDA":
        paths["s201.q4cdn.com"] = r"/141608511/files/(?:content_files|doc_financials)/[A-Za-z0-9_./-]+\.pdf"
        paths["investor.nvidia.com"] = r"/files/(?:content_files|doc_financials)/[A-Za-z0-9_./-]+\.pdf"
    elif symbol == "MSFT":
        paths["www.microsoft.com"] = rf"/en-us/investor/events/fy-{year}/earnings-fy-{year}-q{quarter}/?"
    elif symbol in ("GOOG", "GOOGL"):
        paths["abc.xyz"] = rf"/investor/events/event-details/20\d{{2}}/{year}-Q{quarter}-Earnings-Call-[\w-]+/(?:default\.aspx)?"
    elif symbol == "ARM":
        paths["investors.arm.com"] = r"/financials/quarterly-annual-results" if date_reference else (
            r"/static-files/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
        )
    return bool(".." not in parsed.path.split("/") and re.fullmatch(paths.get(parsed.hostname, r"(?!)"), parsed.path))


def _snapshot_summary(items: object) -> bool:
    if not isinstance(items, list) or not 1 <= len(items) <= 3:
        return False
    categories = set()
    excerpt_words = 0
    for item in items:
        if not isinstance(item, dict) or item.get("category") not in ("management", "guidance", "qa"):
            return False
        category = item["category"]
        text_value = item.get("text")
        if category in categories or item.get("format") not in ("fact", "excerpt") or not isinstance(text_value, str):
            return False
        if not text_value.strip() or len(text_value) > 500 or any(
            field is not None and (not isinstance(field, str) or len(field) > 500)
            for field in (item.get("speaker"), item.get("text_zh"))
        ):
            return False
        if item["format"] == "excerpt":
            excerpt_words += len(text_value.split())
        categories.add(category)
    return excerpt_words <= 25


def _bundled_snapshot(symbol, year, quarter, period_end, call_date, now) -> dict | None:
    matches = [item for item in _bundled_snapshots() if (
        item.get("symbol"), item.get("fiscal_year"), item.get("fiscal_quarter"), item.get("period_end")
    ) == (symbol, year, quarter, period_end.isoformat())]
    if len(matches) != 1:
        return None
    row = matches[0]
    payload = row.get("payload")
    proof = row.get("period_proof")
    if not isinstance(payload, dict) or not isinstance(proof, dict):
        return None
    proof_url = proof.get("url")
    if not isinstance(proof_url, str) or not _safe_url(proof_url):
        return None
    origin = urlsplit(proof_url)
    if proof.get("kind") == "sec_filing":
        if origin.hostname not in {"www.sec.gov", "sec.gov"} or not origin.path.startswith("/Archives/edgar/data/"):
            return None
    elif proof.get("kind") == "issuer_press_release" and symbol == "NVDA":
        if origin.hostname != "investor.nvidia.com" or not origin.path.startswith("/news/press-release-details/"):
            return None
    else:
        return None
    observed = _aware(payload.get("first_observed_at"))
    try:
        day = date.fromisoformat(payload["call_date"])
    except (KeyError, ValueError, TypeError):
        return None
    stamp = _aware(payload.get("call_at"))
    published = _aware(payload.get("published_at"))
    if (observed is None or observed > now
            or not period_end <= day <= observed.astimezone(_NY).date() or (call_date and call_date != day)
            or (payload.get("call_at") is not None and (not stamp or stamp > observed or stamp.astimezone(_NY).date() != day))
            or (payload.get("published_at") is not None and (not published or published > observed
                or published.astimezone(_NY).date() < day or (stamp and published < stamp)))):
        return None
    link, date_link, label = (payload.get(key) for key in ("source_url", "call_date_source_url", "source_label"))
    if (not _snapshot_url(link, symbol, year, quarter)
            or (date_link and not _snapshot_url(date_link, symbol, year, quarter, date_reference=True))
            or not isinstance(label, str) or not label.strip() or len(label) > 100
            or payload.get("source_kind") not in ("full_transcript", "prepared_remarks")
            or not _snapshot_summary(payload.get("summary"))):
        return None
    keys = ("call_date", "call_at", "published_at", "first_observed_at", "source_kind", "source_label", "source_url",
            "call_date_source_url", "summary")
    return {**{key: payload.get(key) for key in keys}, "reason": None, "source_quality": "seed_snapshot"}


def _collect(path, key, symbol, year, quarter, period_end, call_date, alpha_key):
    lease_key = f"lease:{key}"
    lease = claim_earnings_refresh(path, lease_key, 90)
    if lease is None:
        return
    payload = {"reason": "transcript_unavailable"}
    ttl = _UNAVAILABLE_TTL
    try:
        if key in read_earnings_observations(path, [key]):
            return
        now = _now()
        official = _from_official(symbol, year, quarter, call_date, now)
        yahoo = None
        candidates = []
        for material in (official,):
            if material and _suitable(material, period_end, call_date, now):
                candidates.append((material, _summary(material)))
        if not any(candidate.source_kind == "full_transcript" and summary for candidate, summary in candidates):
            yahoo = _find_yahoo(symbol, year, quarter)
            if yahoo and _suitable(yahoo, period_end, call_date, now):
                candidates.append((yahoo, _summary(yahoo)))
        if not any(candidate.turns for candidate, _ in candidates):
            snapshot = _bundled_snapshot(symbol, year, quarter, period_end, call_date, now)
            if snapshot:
                payload, ttl = snapshot, _SNAPSHOT_REFRESH_TTL
                return
        dated = next((candidate for candidate, _ in candidates), None)
        if (alpha_key and dated and not any(candidate.source_kind == "full_transcript" and summary
                                           for candidate, summary in candidates) and _alpha_budget(path, now)):
            try:
                alpha = _fetch_alpha(symbol, year, quarter, alpha_key, dated)
                if alpha and _suitable(alpha, period_end, call_date, now):
                    candidates.append((alpha, _summary(alpha)))
            except (_CalendarFetchError, OSError, ValueError):
                pass
        material, summary = max(candidates, default=(None, []), key=lambda item: (bool(item[1]), item[0].source_kind == "full_transcript"))
        if material:
            payload = {
                "call_date": material.call_date.isoformat(),
                "call_at": material.call_at.isoformat() if material.call_at else None,
                "published_at": material.published_at.isoformat() if material.published_at else None,
                "first_observed_at": _now().isoformat(), "source_kind": material.source_kind,
                "source_label": material.source_label, "source_url": material.source_url,
                "call_date_source_url": material.call_date_source_url, "summary": summary,
                "reason": None if summary else "summary_unavailable", "source_quality": "live",
            }
            ttl = _AVAILABLE_TTL if summary else _UNAVAILABLE_TTL
    except (OSError, TypeError, ValueError):
        pass
    finally:
        # Release only this worker's claim and keep new observations if another worker beat us to them.
        existing = read_earnings_observations(path, [key])
        rows = {} if key in existing else {key: (time() + ttl, payload)}
        write_earnings_observations(path, rows, release=(lease_key, lease))


def _response(base: dict, payload: dict, as_of: datetime) -> dict:
    call_date = payload.get("call_date")
    if call_date:
        call_at, published_at = _aware(payload.get("call_at")), _aware(payload.get("published_at"))
        known_by = published_at or _aware(payload.get("first_observed_at"))
        day = as_of.astimezone(_NY).date().isoformat()
        if (not known_by or known_by > as_of or call_date > day
                or (call_at and call_at > as_of) or (not call_at and call_date == day)):
            return {**base, "reason": "not_yet_available_as_of"}
    public = {key: value for key, value in payload.items() if key != "first_observed_at"}
    if call_date:
        public["source_quality"] = payload.get("source_quality", "live")
        public["source_observed_at"] = payload.get("first_observed_at")
    return {**base, **public, "status": "available" if payload.get("source_url") else "unavailable"}


def get_us_earnings_call(
    stock_code: str, *, fiscal_year: int, fiscal_quarter: int, period_end: date,
    cutoff: datetime | None = None, call_date: date | None = None, config: Config | None = None,
    cache_only: bool = False, wait_seconds: float = 0.25,
) -> dict:
    """Read one issuer/fiscal-period summary; refresh only for this explicit request."""
    symbol = earnings_symbol(stock_code) if isinstance(stock_code, str) else ""
    base = {
        "stock_code": symbol, "fiscal_year": fiscal_year, "fiscal_quarter": fiscal_quarter,
        "period_end": period_end.isoformat() if type(period_end) is date else None,
        "status": "unavailable", "call_date": None, "call_at": None, "published_at": None,
        "source_kind": None, "source_label": None, "source_url": None,
        "call_date_source_url": None, "reason": None, "summary": [],
    }
    if not _SYMBOL.fullmatch(symbol) or not is_us_stock_code(symbol):
        return {**base, "reason": "unsupported_symbol"}
    if (type(fiscal_year) is not int or not 2010 <= fiscal_year <= 2200 or type(fiscal_quarter) is not int
            or not 1 <= fiscal_quarter <= 4 or type(period_end) is not date
            or (call_date is not None and (type(call_date) is not date or call_date < period_end))):
        return {**base, "reason": "invalid_fiscal_period"}
    now = _now()
    if cutoff is not None and not _aware(cutoff):
        return {**base, "reason": "invalid_fiscal_period"}
    as_of = min(now, cutoff) if cutoff is not None else now
    if max(period_end, call_date or period_end) > as_of.astimezone(_NY).date():
        return {**base, "reason": "not_yet_available_as_of"}
    if config is None:
        from src.config import get_config
        config = get_config()
    path = _cache_path(config)
    key = f"earnings-call:v1:{symbol}:{fiscal_year}:Q{fiscal_quarter}:{period_end}:{call_date or '-'}"
    cached = read_earnings_observations(path, [key]).get(key)
    if cached:
        payload = cached[1]
        if not payload.get("source_url"):
            payload = _bundled_snapshot(symbol, fiscal_year, fiscal_quarter, period_end, call_date, now) or payload
        return _response(base, payload, as_of)
    if cache_only:
        return {**base, "reason": "transcript_unavailable"}
    with _LOCK:
        for completed in [item for item, task in _JOBS.items() if task.done()]:
            del _JOBS[completed]
        scope = (path, key)
        job = _JOBS.get(scope)
        if job is None and len(_JOBS) < 6:
            alpha_key = (getattr(config, "alphavantage_api_key", None) or "").strip()
            job = _JOBS[scope] = _POOL.submit(_collect, path, key, symbol, fiscal_year, fiscal_quarter, period_end, call_date, alpha_key)
    if job is not None and wait_seconds > 0:
        try:
            job.result(timeout=min(wait_seconds, 1.0))
        except TimeoutError:
            pass
        cached = read_earnings_observations(path, [key]).get(key)
        if cached:
            return _response(base, cached[1], as_of if cutoff is not None else _now())
    return {**base, "status": "pending", "reason": "lookup_pending"}
