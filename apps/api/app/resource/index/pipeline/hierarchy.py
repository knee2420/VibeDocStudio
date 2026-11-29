"""포맷 독립 표준 계층 컴파일러 (`Canonical Hierarchy Compiler`, L0~L5).

어떤 문서(1,000~2,000p 무목차 PDF · 실무 RFP · 웹페이지 HTML · Markdown · 비정형 평문)가 들어와도
동일한 5층 표준 계층 AST (`L0 Document → L1 Division → L2 Unit → L3 Section → L4 Clause → L5 Typed Block`)
로 정규화한다.

4단 폭포수(Waterfall) 파이프라인:
  Stage 0  노이즈 정화(반복 머리글/꼬리글/쪽번호) + 인쇄쪽 ↔ PDF쪽 오프셋 산출 (`pageOffsetMap`)
  Stage 1  선언 목차 추출 (PDF 임베디드 북마크 → 앞 1~15쪽 인쇄 목차 파싱 → 본문 페이지 앵커링)
  Stage 2  문서별 타이포그래피 · 기하 스타일 문법 학습 (L1~L4 제목 vs L5 callout · warning · example 격리)
  Stage 3  완전 비정형/무계층 문서 대응 — 의미 전환/크기 기반 `origin="synthetic"` 가상 계층 강제 주입
  Stage 4  Hierarchy Linter — 목차 커버리지 · 레벨 점프 복구 · 비대 노드 감지 · 고아 블록 0건 검증
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Optional

from harness_kit import packs

from .contracts import (
    BlockRole,
    DocBlock,
    HierarchyNode,
    HierarchyOrigin,
    SourceDoc,
    union_bboxes,
)
from .trace import PipelineTracer

_LEX = packs.data("resource:index/lexicon.ko.json")
_PDF_HEADING = packs.compile_rx(_LEX["pdfHeading"])
_FIG_CAPTION = packs.compile_rx(_LEX["figCaption"])
_TABLE_CAPTION = packs.compile_rx(_LEX["tableCaption"])

_HEADING_MD = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")

# --- Stage 0: 노이즈 & 쪽번호 오프셋 ----------------------------------------------------

_DIGIT_NORM = re.compile(r"\d+")
_PAGE_NO_PATTERNS = (
    re.compile(r"^\s*\|\s*(\d{1,4})\s*\|\s*$"),
    re.compile(r"^\s*[-–—]\s*(\d{1,4})\s*[-–—]\s*$"),
    re.compile(r"^\s*(?:p\.?|page)\s*(\d{1,4})\s*$", re.I),
    re.compile(r"^\s*(\d{1,4})\s*/\s*\d{1,4}\s*$"),
    re.compile(r"^\s*(\d{1,4})\s*$"),
)

# --- Stage 1: 인쇄 목차(Printed TOC) 패턴 -----------------------------------------------

_TOC_HEADER_RE = re.compile(
    r"(?:CONTENTS(?:\s+AT\s+A\s+GUIDE)?|TABLE\s+OF\s+CONTENTS|목\s*차|차\s*례)",
    re.I,
)
_PART_RE = re.compile(r"^(?:Part|PART|제\s*\d+\s*부|부)\s*([ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩIVX0-9]+)(?=[\s.:：\-]|$)(.*)$")
_CHAPTER_RE = re.compile(r"^(?:(?:Chapter|CHAPTER)\s+(\d+)|제\s*(\d+)\s*장)(?=[\s.:：\-]|$)(.*)$")
_APPENDIX_RE = re.compile(
    r"^(?:\[\s*(?:부록|별첨|붙임)\s*[0-9ⅠⅡⅢⅣⅤA-Z]+[^\]]*\]|(?:부록|별첨|붙임)\s+[0-9ⅠⅡⅢⅣⅤA-Z]+(?:호)?[.\s:：\-]+.+)$"
)
_DOT_LEADER_RE = re.compile(r"^(.+?)\s*[·•.…\-_]{2,}\s*(\d{1,4})\s*$")
_TRAILING_PAGE_RE = re.compile(r"^(.+?)\s+(\d{1,4})\s*$")
_ROMAN_NUM_RE = re.compile(r"^[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩIVX]+$")

# --- Stage 2: L5 특수 역할 (콜아웃 · 유의사항 · 사례) 패턴 ------------------------------

_CALLOUT_BADGE_RE = re.compile(
    r"^(KEY\s*POINT|KEYPOINT|ADVICE|TIP|NOTE|CHECK\s*POINT|핵심\s*요약|참고|주의)\s*[:：]?\s*(.*)$",
    re.I,
)
_WARNING_HEADING_RE = re.compile(
    r"^(?:[❏■□▪▸▶•◦●○※]\s*)?(?:작성\s*시\s*)?(?:유의\s*사항|주의\s*사항|필수\s*확인\s*사항|체크\s*포인트)(.*)$"
)
_EXAMPLE_HEADING_RE = re.compile(
    r"^(?:<[^>]{2,80}(?:사례|예시|양식|표준양식)[^>]*>|.*(?:작성\s*실무\s*사례|작성\s*사례|구축\s*사례)\s*)$"
)
_SIDEBAR_Q_END_RE = re.compile(r"(?:\?|하나요|인가요|할까요|무엇일까요|어떻게|왜\s+)")


@dataclass
class RawPdfLine:
    page: int
    text: str
    bbox: list[int]  # [y0, x0, y1, x1] in 0..1000
    size: float
    bold: bool
    font: str
    color: int = 0

    @property
    def width(self) -> int:
        return max(0, self.bbox[3] - self.bbox[1])

    @property
    def height(self) -> int:
        return max(0, self.bbox[2] - self.bbox[0])


@dataclass
class RawPdfTable:
    page: int
    bbox: list[int]
    rows: list[list[str]]
    index_on_page: int


@dataclass
class RawPdfFigure:
    page: int
    bbox: list[int]
    xref: int
    width_px: int
    height_px: int
    index_on_page: int
    caption: str = ""
    target: str = ""


@dataclass
class RawPdfPage:
    page: int
    width_pt: float
    height_pt: float
    lines: list[RawPdfLine] = field(default_factory=list)
    tables: list[RawPdfTable] = field(default_factory=list)
    figures: list[RawPdfFigure] = field(default_factory=list)


@dataclass
class DeclaredTocItem:
    level: int  # 1..4
    title: str
    printed_page: Optional[int] = None
    pdf_page: Optional[int] = None
    matched_page: Optional[int] = None
    origin: str = "printed_toc"


@dataclass
class CompiledPdfDoc:
    text: str
    page_starts: list[int]
    title: str
    blocks: list[DocBlock]
    hierarchy: list[HierarchyNode]
    page_offset: Optional[int]
    metrics: dict[str, Any]
    warnings: list[str]


def _norm_template(text: str) -> str:
    return re.sub(r"\s+", " ", _DIGIT_NORM.sub("#", text.strip())).strip()


def _extract_page_number(text: str) -> Optional[int]:
    t = text.strip()
    for rx in _PAGE_NO_PATTERNS:
        m = rx.match(t)
        if m:
            val = int(m.group(1))
            if 1 <= val <= 4000:
                return val
    return None


def _detect_noise_and_offset(
    pages: list[RawPdfPage],
    body_size: float = 10.0,
) -> tuple[set[str], set[str], Optional[int], dict[int, int], dict[str, Any]]:
    """Stage 0: 반복 머리글/꼬리글 탐지 + 인쇄 쪽번호 ↔ PDF 페이지 오프셋 산출."""
    n_pages = len(pages)
    if n_pages < 3:
        return set(), set(), None, {}, {"headersStripped": 0, "footersStripped": 0, "offset": None, "offsetConfidence": 0.0}

    top_counts: Counter[str] = Counter()
    bot_counts: Counter[str] = Counter()
    # 극단 여백(y0 < 58 / y1 > 942) + 작은 폰트(<= body*0.94)의 Part/Chapter 별 러닝헤더도 별도 집계
    extreme_top_counts: Counter[str] = Counter()
    extreme_bot_counts: Counter[str] = Counter()
    offset_votes: Counter[int] = Counter()
    printed_by_pdf: dict[int, int] = {}

    for pg in pages:
        seen_top: set[str] = set()
        seen_bot: set[str] = set()
        seen_ext_top: set[str] = set()
        seen_ext_bot: set[str] = set()
        for ln in pg.lines:
            if not ln.text.strip():
                continue
            y0, y1 = ln.bbox[0], ln.bbox[2]
            tmpl = _norm_template(ln.text)
            if y0 < 95:
                seen_top.add(tmpl)
                if y0 < 58 and ln.size <= body_size * 0.94:
                    seen_ext_top.add(tmpl)
                pno = _extract_page_number(ln.text)
                if pno is not None and abs(pg.page - pno) <= 60:
                    offset_votes[pg.page - pno] += 1
                    printed_by_pdf[pg.page] = pno
            elif y1 > 905:
                seen_bot.add(tmpl)
                if y1 > 942 and ln.size <= body_size * 0.94:
                    seen_ext_bot.add(tmpl)
                pno = _extract_page_number(ln.text)
                if pno is not None and abs(pg.page - pno) <= 60:
                    offset_votes[pg.page - pno] += 1
                    printed_by_pdf[pg.page] = pno
        top_counts.update(seen_top)
        bot_counts.update(seen_bot)
        extreme_top_counts.update(seen_ext_top)
        extreme_bot_counts.update(seen_ext_bot)

    threshold = max(3, int(n_pages * 0.08))
    header_tmpls = {t for t, c in top_counts.items() if c >= threshold} | {
        t for t, c in extreme_top_counts.items() if c >= 3
    }
    footer_tmpls = {t for t, c in bot_counts.items() if c >= threshold} | {
        t for t, c in extreme_bot_counts.items() if c >= 3
    }

    page_offset: Optional[int] = None
    confidence = 0.0
    if offset_votes:
        best_off, best_cnt = offset_votes.most_common(1)[0]
        total_votes = sum(offset_votes.values())
        if best_cnt >= 3 and best_cnt / max(total_votes, 1) >= 0.45:
            page_offset = best_off
            confidence = round(best_cnt / max(total_votes, 1), 3)

    return header_tmpls, footer_tmpls, page_offset, printed_by_pdf, {
        "headerTemplates": len(header_tmpls),
        "footerTemplates": len(footer_tmpls),
        "offset": page_offset,
        "offsetConfidence": confidence,
        "printedPagesDetected": len(printed_by_pdf),
    }


def _strip_noise_lines(
    pages: list[RawPdfPage],
    header_tmpls: set[str],
    footer_tmpls: set[str],
) -> tuple[list[list[RawPdfLine]], int, int]:
    cleaned_pages: list[list[RawPdfLine]] = []
    h_stripped = 0
    f_stripped = 0
    for pg in pages:
        kept: list[RawPdfLine] = []
        for ln in pg.lines:
            txt = ln.text.strip()
            if not txt:
                continue
            tmpl = _norm_template(txt)
            if ln.bbox[0] < 95 and (tmpl in header_tmpls or _extract_page_number(txt) is not None):
                h_stripped += 1
                continue
            if ln.bbox[2] > 905 and (tmpl in footer_tmpls or _extract_page_number(txt) is not None):
                f_stripped += 1
                continue
            kept.append(ln)
        cleaned_pages.append(kept)
    return cleaned_pages, h_stripped, f_stripped


# --- Stage 1: 선언 목차(Embedded TOC / Printed TOC) 추출 --------------------------------

def _merge_visual_rows(lines: list[RawPdfLine]) -> list[str]:
    """같은 시각적 행(세로 구간이 30% 이상 겹치거나 y 중심차 <= 6)에 놓인 PDF 줄들을 x0 순으로 합친다."""
    ordered = sorted((ln for ln in lines if ln.text.strip()), key=lambda l: (l.bbox[0], l.bbox[1]))
    rows: list[list[RawPdfLine]] = []
    for ln in ordered:
        placed = False
        y0, _, y1, _ = ln.bbox
        h = max(1, y1 - y0)
        cy = (y0 + y1) / 2.0
        for row in reversed(rows[-4:]):
            ry0 = min(r.bbox[0] for r in row)
            ry1 = max(r.bbox[2] for r in row)
            rh = max(1, ry1 - ry0)
            rcy = (ry0 + ry1) / 2.0
            overlap = min(y1, ry1) - max(y0, ry0)
            if overlap >= 0.3 * min(h, rh) or abs(cy - rcy) <= 6.0:
                row.append(ln)
                placed = True
                break
        if not placed:
            rows.append([ln])
    rows.sort(key=lambda r: min(l.bbox[0] for l in r))
    merged: list[str] = []
    for row in rows:
        row.sort(key=lambda l: l.bbox[1])
        text = " ".join(l.text.strip() for l in row if l.text.strip()).strip()
        if text:
            merged.append(text)
    return merged


def _parse_printed_toc(
    cleaned_pages: list[list[RawPdfLine]],
    page_offset: Optional[int],
    total_pages: int,
) -> tuple[list[DeclaredTocItem], list[int]]:
    """앞 1~15쪽에서 인쇄 목차(CONTENTS / 목차 / 차례)를 탐지 · 파싱한다."""
    scan_limit = min(15, len(cleaned_pages))
    toc_pages: list[int] = []
    rows_by_page: dict[int, list[str]] = {}

    for idx in range(scan_limit):
        # 첫 목차 블록이 끝난 뒤 연속되지 않은 페이지는 목차로 간주하지 않는다 (가이드 활용표 오탐 차단)
        if toc_pages and (idx + 1) > toc_pages[-1] + 1:
            break
        vrows = _merge_visual_rows(cleaned_pages[idx])
        if not vrows:
            continue
        has_header = any(_TOC_HEADER_RE.search(l) for l in vrows[:8])
        dot_hits = sum(1 for l in vrows if _DOT_LEADER_RE.match(l))
        paged_chap_hits = sum(
            1 for l in vrows
            if (_CHAPTER_RE.match(l) or _APPENDIX_RE.match(l))
            and _TRAILING_PAGE_RE.match(l)
            and not re.fullmatch(r"(?:Chapter|CHAPTER)\s+\d+", l)
        )
        if has_header or dot_hits >= 4 or paged_chap_hits >= 4:
            toc_pages.append(idx + 1)
            rows_by_page[idx + 1] = vrows
        elif toc_pages and (idx + 1) == toc_pages[-1] + 1 and (dot_hits >= 3 or paged_chap_hits >= 3):
            toc_pages.append(idx + 1)
            rows_by_page[idx + 1] = vrows

    if not toc_pages:
        return [], []

    items: list[DeclaredTocItem] = []
    seen_keys: set[tuple[int, str]] = set()
    off = page_offset or 0

    def push_item(it: DeclaredTocItem) -> None:
        key = (it.level, re.sub(r"\s+", " ", it.title).strip().lower())
        if key in seen_keys:
            return
        seen_keys.add(key)
        items.append(it)

    for pno in toc_pages:
        raw_lines = rows_by_page.get(pno) or _merge_visual_rows(cleaned_pages[pno - 1])
        i = 0
        while i < len(raw_lines):
            cur = raw_lines[i]
            if _TOC_HEADER_RE.fullmatch(cur) or cur.upper() == "CONTENTS AT A GUIDE":
                i += 1
                continue
            # 목차 하단의 단순 불릿 요약(`• 배경 및 목적`)은 쪽번호 없으면 건너뛴다
            if cur.startswith("•") and not _DOT_LEADER_RE.match(cur):
                i += 1
                continue

            # 1) 점선 리더 (`가. 사업개요 ··· 1`, `[붙임 1호] ... 38`)
            dm = _DOT_LEADER_RE.match(cur)
            if dm:
                title = dm.group(1).strip()
                p_printed = int(dm.group(2))
                lvl = _guess_toc_level(title)
                push_item(DeclaredTocItem(
                    level=lvl,
                    title=title,
                    printed_page=p_printed,
                    pdf_page=min(total_pages, max(1, p_printed + off)) if p_printed <= total_pages else None,
                ))
                i += 1
                continue

            # 2) Part Ⅰ / Part Ⅱ (제목이 같은 행 또는 다음 행에 분리된 레이아웃 지원)
            pm = _PART_RE.match(cur)
            if pm:
                part_label = cur
                rest = pm.group(2).strip()
                if not rest and i + 1 < len(raw_lines):
                    nxt = raw_lines[i + 1]
                    if not (_CHAPTER_RE.match(nxt) or _PART_RE.match(nxt) or _APPENDIX_RE.match(nxt) or nxt.isdigit()):
                        part_label = f"{cur} {nxt}"
                        i += 1
                push_item(DeclaredTocItem(level=1, title=part_label))
                i += 1
                continue

            # 3) Chapter N + 제목 + 쪽번호 (시각적 행 병합으로 한 줄에 모임)
            cm = _CHAPTER_RE.match(cur)
            if cm:
                title = cur
                p_printed: Optional[int] = None
                tm = _TRAILING_PAGE_RE.match(cur)
                if tm and not re.fullmatch(r"(?:Chapter|CHAPTER)\s+\d+", cur):
                    cand_title = tm.group(1).strip()
                    cand_pg = int(tm.group(2))
                    if cand_title and 1 <= cand_pg <= total_pages:
                        title = cand_title
                        p_printed = cand_pg
                if p_printed is None and i + 1 < len(raw_lines):
                    nxt = raw_lines[i + 1]
                    if not (_CHAPTER_RE.match(nxt) or _PART_RE.match(nxt) or _APPENDIX_RE.match(nxt)):
                        tm2 = _TRAILING_PAGE_RE.match(nxt)
                        if tm2 and int(tm2.group(2)) <= total_pages:
                            title = f"{cur} {tm2.group(1).strip()}"
                            p_printed = int(tm2.group(2))
                            i += 1
                        elif nxt.isdigit() and 1 <= int(nxt) <= total_pages:
                            p_printed = int(nxt)
                            i += 1
                push_item(DeclaredTocItem(
                    level=2,
                    title=title,
                    printed_page=p_printed,
                    pdf_page=min(total_pages, max(1, p_printed + off)) if p_printed is not None else None,
                ))
                i += 1
                continue

            # 4) 부록 / 별첨 / 붙임
            am = _APPENDIX_RE.match(cur)
            if am:
                title = cur
                p_printed = None
                tm = _TRAILING_PAGE_RE.match(cur)
                if tm and 1 <= int(tm.group(2)) <= total_pages:
                    title = tm.group(1).strip()
                    p_printed = int(tm.group(2))
                push_item(DeclaredTocItem(
                    level=1,
                    title=title,
                    printed_page=p_printed,
                    pdf_page=min(total_pages, max(1, p_printed + off)) if p_printed else None,
                ))
                i += 1
                continue

            # 5) 부록 블록 끝에 쪽번호만 따로 나열된 경우 보조 채움
            if cur.isdigit():
                val = int(cur)
                if 1 <= val <= total_pages:
                    unpaged = [it for it in items if it.printed_page is None and _APPENDIX_RE.match(it.title)]
                    if unpaged:
                        target_it = unpaged[0]
                        target_it.printed_page = val
                        target_it.pdf_page = min(total_pages, max(1, val + off))
            i += 1

    # Part 항목에 첫 하위 Chapter 의 직전/같은 페이지를 보간해 준다
    for idx, it in enumerate(items):
        if it.level == 1 and it.pdf_page is None:
            for nxt in items[idx + 1 :]:
                if nxt.pdf_page is not None:
                    it.pdf_page = max(1, nxt.pdf_page - 1)
                    break

    return items, toc_pages


def _guess_toc_level(title: str) -> int:
    t = title.strip()
    if _PART_RE.match(t) or _APPENDIX_RE.match(t) or re.match(r"^(?:[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]\.|제\s*\d+\s*[편부장])", t):
        return 1
    if _CHAPTER_RE.match(t) or re.match(r"^(?:[가-하]|\d+)\.\s+", t):
        return 2
    if re.match(r"^\d+\.\d+\s+|^\d+\)\s+|^[가-하]\)\s+", t):
        return 3
    return 4


def _title_tokens(text: str) -> set[str]:
    cleaned = re.sub(r"^(?:Part|Chapter|제\s*\d+\s*[편부부록장]|부록|별첨|붙임)\s*[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩIVX0-9.\-]*\s*", "", text, flags=re.I)
    return {t.lower() for t in re.findall(r"[A-Za-z0-9]{2,}|[가-힣]{2,}", cleaned)}


def _anchor_declared_toc(
    items: list[DeclaredTocItem],
    cleaned_pages: list[list[RawPdfLine]],
    toc_pages: set[int],
) -> dict[int, list[DeclaredTocItem]]:
    """Stage 1 후반: 선언 목차 항목을 실제 본문 페이지에 앵커링 (오프셋 ±3쪽 탐색)."""
    anchored: dict[int, list[DeclaredTocItem]] = defaultdict(list)
    total = len(cleaned_pages)
    if not items:
        return anchored

    part_divider_pages: set[int] = set()
    for item in items:
        guess = item.pdf_page
        toks = _title_tokens(item.title)
        best_page: Optional[int] = None
        best_score = 0.0

        if guess is not None:
            # 추측 페이지 ±3쪽 우선 탐색
            candidates = [p for p in range(max(1, guess - 3), min(total, guess + 3) + 1) if p not in toc_pages]
        else:
            candidates = [p for p in range(1, total + 1) if p not in toc_pages]

        for pno in candidates:
            # L2 Chapter 가 바로 앞쪽 L1 Part 간지(미니목차 포함)에 빨려 들어가지 않도록 감점
            page_text = " ".join(ln.text for ln in cleaned_pages[pno - 1])
            page_toks = _title_tokens(page_text)
            if not toks:
                continue
            overlap = len(toks & page_toks) / len(toks)
            # 추측 페이지(오프셋 보정 완료)에 가까울수록 강한 가산점
            dist_bonus = 0.40 if guess is not None and pno == guess else (0.12 if guess is not None and abs(pno - guess) == 1 else 0.0)
            part_penalty = -0.30 if (item.level >= 2 and pno in part_divider_pages and guess is not None and pno != guess) else 0.0
            score = overlap + dist_bonus + part_penalty
            if overlap >= 0.45 and score > best_score:
                best_score = score
                best_page = pno

        if best_page is None and guess is not None and 1 <= guess <= total and guess not in toc_pages:
            best_page = guess
        if best_page is not None:
            item.matched_page = best_page
            anchored[best_page].append(item)
            if item.level == 1 and _PART_RE.match(item.title):
                part_divider_pages.add(best_page)

    return anchored


# --- Stage 2: 타이포그래피 스타일 문법 & L5 역할 격리 -----------------------------------

def _compute_body_size(cleaned_pages: list[list[RawPdfLine]]) -> float:
    weighted: Counter[float] = Counter()
    for lines in cleaned_pages:
        for ln in lines:
            if len(ln.text) >= 12:
                weighted[round(ln.size, 1)] += len(ln.text)
    if not weighted:
        return 10.0
    return weighted.most_common(1)[0][0]


def _build_style_clusters(cleaned_pages: list[list[RawPdfLine]], body_size: float) -> list[dict[str, Any]]:
    counts: Counter[tuple[float, bool, str]] = Counter()
    examples: dict[tuple[float, bool, str], list[str]] = defaultdict(list)
    x_sums: dict[tuple[float, bool, str], list[int]] = defaultdict(list)
    w_sums: dict[tuple[float, bool, str], list[int]] = defaultdict(list)

    for lines in cleaned_pages:
        for ln in lines:
            if len(ln.text) > 85:
                continue
            key = (round(ln.size, 1), ln.bold, ln.font[:24])
            counts[key] += 1
            x_sums[key].append(ln.bbox[1])
            w_sums[key].append(ln.width)
            if len(examples[key]) < 3:
                examples[key].append(f"p{ln.page}: {ln.text[:48]}")

    clusters: list[dict[str, Any]] = []
    for key, cnt in sorted(counts.items(), key=lambda kv: (-kv[0][0], -kv[1]))[:25]:
        sz, bold, font = key
        avg_x = round(sum(x_sums[key]) / len(x_sums[key]))
        avg_w = round(sum(w_sums[key]) / len(w_sums[key]))
        role = _classify_style_cluster(sz, bold, avg_x, avg_w, body_size, examples[key])
        clusters.append({
            "size": sz,
            "bold": bold,
            "font": font,
            "count": cnt,
            "avgX": avg_x,
            "avgWidth": avg_w,
            "role": role,
            "samples": examples[key],
        })
    return clusters


def _classify_style_cluster(
    size: float,
    bold: bool,
    avg_x: int,
    avg_w: int,
    body_size: float,
    samples: list[str],
) -> str:
    joined = " ".join(samples)
    if size >= body_size * 2.4:
        return "L1"
    if size >= body_size * 1.85:
        return "L2"
    # 왼쪽 여백 좁은 폭(x0 < 220, width < 210)에 세로로 꺾인 박스 (사이드 질문 / KEYPOINT)
    if avg_x < 220 and avg_w < 210 and ("?" in joined or "KEYPOINT" in joined.upper() or "ADVICE" in joined.upper()):
        return "callout"
    if size >= body_size * 1.25 and bold:
        return "L3"
    if size >= body_size * 1.12 and bold:
        return "L4"
    return "body"


def _is_sidebar_callout_line(ln: RawPdfLine) -> bool:
    """왼쪽 여백의 좁은 콜아웃 열(x0 < 235, x1 < 310, 폭 < 220) 여부."""
    return ln.bbox[1] < 235 and ln.bbox[3] < 310 and ln.width < 220


def _group_sidebar_callouts(
    lines: list[RawPdfLine],
    tables: list[RawPdfTable] | None = None,
) -> tuple[list[RawPdfLine], list[tuple[str, str, list[int]]]]:
    """한 페이지에서 왼쪽 여백의 KEYPOINT / ADVICE / 사이드 질문 박스를 본문에서 분리한다.

    표 내부 셀은 절대 사이드바 콜아웃으로 오분류하지 않는다.
    반환: (남은 본문 줄 목록, [(subrole, text, union_bbox)])
    """
    if not lines:
        return [], []
    tbls = tables or []
    # 본문 메인 컬럼이 오른쪽(x0 >= 250)에 존재하는 2컬럼 레이아웃인지 확인 (표 바깥 줄 기준)
    main_col_lines = sum(
        1 for ln in lines
        if ln.bbox[1] >= 250 and ln.width >= 250 and not _is_inside_any_table(ln.bbox, tbls)
    )
    if main_col_lines < 3:
        return lines, []

    sidebar: list[RawPdfLine] = []
    main: list[RawPdfLine] = []
    for ln in lines:
        if not _is_inside_any_table(ln.bbox, tbls) and _is_sidebar_callout_line(ln):
            sidebar.append(ln)
        else:
            main.append(ln)

    if not sidebar:
        return lines, []

    sidebar.sort(key=lambda l: (l.bbox[0], l.bbox[1]))
    groups: list[list[RawPdfLine]] = []
    for ln in sidebar:
        if groups and (ln.bbox[0] - groups[-1][-1].bbox[2]) <= 26:
            groups[-1].append(ln)
        else:
            groups.append([ln])

    callouts: list[tuple[str, str, list[int]]] = []
    reinsert: list[RawPdfLine] = []
    for grp in groups:
        text = " ".join(l.text.strip() for l in grp if l.text.strip()).strip()
        if not text:
            continue
        box = union_bboxes([l.bbox for l in grp]) or grp[0].bbox
        m_badge = _CALLOUT_BADGE_RE.match(text)
        if m_badge:
            badge = re.sub(r"\s+", "", m_badge.group(1).upper())
            body = m_badge.group(2).strip() or text
            callouts.append((badge, f"{badge}: {body}", box))
        elif _SIDEBAR_Q_END_RE.search(text) and len(text) <= 120:
            callouts.append(("sidebar_question", text, box))
        else:
            # 배지나 질문이 아닌 일반 좌측 텍스트(짧은 단락/간지/번호)는 본문으로 돌려보낸다
            reinsert.extend(grp)

    if reinsert:
        main = sorted([*main, *reinsert], key=lambda l: (l.bbox[0], l.bbox[1]))
    return main, callouts


_DECORATIVE_BADGE_RE = re.compile(
    r"^(?:CHAPTER|PART|CONTENTS|GUIDE|APPENDIX|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩIVX]+|\d{1,4}|\d{4}\.\s*\d{1,2}\.?)$",
    re.I,
)


def _line_heading_level(ln: RawPdfLine, body_size: float) -> int:
    """개별 본문 줄의 타이포그래피 + 번호 패턴 기반 계층 레벨(0=본문, 1..4=제목)."""
    txt = ln.text.strip()
    if not txt or len(txt) > 80:
        return 0
    # 극단 머리글/꼬리글 영역의 작은 글씨는 절대 제목이 될 수 없다
    if (ln.bbox[0] < 58 or ln.bbox[2] > 942) and ln.size <= body_size * 0.98:
        return 0
    # 표지/간지 장식용 단독 토큰 (`CHAPTER`, `Part`, `Ⅰ`, `01`, `2021` 등) 차단
    if _DECORATIVE_BADGE_RE.fullmatch(txt):
        return 0
    if _FIG_CAPTION.match(txt) or _TABLE_CAPTION.match(txt):
        return 0
    if _WARNING_HEADING_RE.match(txt) or _EXAMPLE_HEADING_RE.match(txt) or _CALLOUT_BADGE_RE.match(txt):
        return 0

    # 1) 명시적 Part / Chapter / 부록
    if _PART_RE.match(txt) or _APPENDIX_RE.match(txt):
        return 1
    if _CHAPTER_RE.match(txt):
        return 2

    # 2) 번호 기반 제목 패턴 + 폰트 크기/볼드 보강
    m = _PDF_HEADING.match(txt)
    if m:
        if m.group(1):
            return 1 if any(k in m.group(1) for k in "편장부") else 2
        if m.group(2):
            depth = m.group(2).strip(".").count(".")
            # 본문 크기와 같고 볼드도 아닌 일반 번호 문장은 제목으로 승격하지 않는다 (오탐 방지)
            if not ln.bold and ln.size <= body_size * 1.05 and len(txt) > 45:
                return 0
            return min(3 + depth, 4) if body_size > 0 and ln.size < body_size * 1.6 else min(2 + depth, 4)
        if m.group(3):
            return 2 if ln.size >= body_size * 1.25 else 3
        return 3 if ln.bold or ln.size >= body_size * 1.1 else 0

    # 3) 순수 타이포그래피 기반 제목 (번호 없어도 뚜렷하게 크고 굵은 짧은 줄)
    if ln.bold and ln.size >= body_size * 1.85 and len(txt) <= 50:
        return 2
    if ln.bold and ln.size >= body_size * 1.32 and len(txt) <= 55:
        return 3
    return 0


def _is_inside_any_table(bbox: list[int], tables: list[RawPdfTable]) -> bool:
    cy = (bbox[0] + bbox[2]) / 2.0
    cx = (bbox[1] + bbox[3]) / 2.0
    for tb in tables:
        if tb.bbox[0] - 4 <= cy <= tb.bbox[2] + 4 and tb.bbox[1] - 4 <= cx <= tb.bbox[3] + 4:
            return True
    return False


# --- 메인 PDF 계층 컴파일러 -------------------------------------------------------------

def compile_pdf_document(
    doc_no: int,
    rel_path: str,
    raw_pages: list[RawPdfPage],
    *,
    embedded_toc: list[list[Any]] | None = None,
    meta_title: str = "",
    fallback_title: str = "",
    tracer: Optional[PipelineTracer] = None,
) -> CompiledPdfDoc:
    """PDF RawPages → 정규화 마크다운 + L0~L4 표준 계층 AST + L5 공간 블록."""
    warnings: list[str] = []
    total_pages = len(raw_pages)

    # Stage 0: 반복 머리글/꼬리글 제거 + 인쇄 쪽번호 오프셋
    prelim_body_size = _compute_body_size([pg.lines for pg in raw_pages])
    header_tmpls, footer_tmpls, page_offset, printed_by_pdf, s0_metrics = _detect_noise_and_offset(
        raw_pages, body_size=prelim_body_size
    )
    cleaned_pages, h_stripped, f_stripped = _strip_noise_lines(raw_pages, header_tmpls, footer_tmpls)
    s0_metrics["headersStripped"] = h_stripped
    s0_metrics["footersStripped"] = f_stripped

    # Stage 1: 선언 목차 (임베디드 북마크 우선, 없으면 앞 1~15쪽 인쇄 목차 파싱)
    declared_items: list[DeclaredTocItem] = []
    toc_pages_set: set[int] = set()
    declared_source = "none"
    if embedded_toc and len(embedded_toc) >= 3:
        declared_source = "pdf_outline"
        for row in embedded_toc:
            if len(row) >= 3:
                lvl = max(1, min(4, int(row[0])))
                ttl = str(row[1]).strip()
                pg = max(1, min(total_pages, int(row[2])))
                if ttl:
                    declared_items.append(DeclaredTocItem(level=lvl, title=ttl, pdf_page=pg, matched_page=pg, origin="pdf_outline"))
        anchored_toc: dict[int, list[DeclaredTocItem]] = defaultdict(list)
        for it in declared_items:
            if it.matched_page is not None:
                anchored_toc[it.matched_page].append(it)
    else:
        parsed_items, toc_page_list = _parse_printed_toc(cleaned_pages, page_offset, total_pages)
        if len(parsed_items) >= 3:
            declared_source = "printed_toc"
            declared_items = parsed_items
            toc_pages_set = set(toc_page_list)
            anchored_toc = _anchor_declared_toc(declared_items, cleaned_pages, toc_pages_set)
        else:
            anchored_toc = {}

    # Stage 2: 타이포그래피 스타일 문법 분석
    body_size = _compute_body_size(cleaned_pages)
    style_clusters = _build_style_clusters(cleaned_pages, body_size)

    # 페이지별 정규화 마크다운 + L5 DocBlock 생성
    lines: list[str] = []
    page_starts: list[int] = []
    blocks: list[DocBlock] = []
    heading_events: list[tuple[int, int, str, HierarchyOrigin, int, Optional[int], Optional[list[int]]]] = []
    # tuple: (line_no_1based, level, title, origin, page, printed_page, bbox)
    title = ""
    block_seq = 0

    def add_block(
        role: BlockRole,
        text: str,
        page: int,
        bbox: Optional[list[int]],
        line_start: int,
        line_end: int,
        subrole: str = "",
        meta: Optional[dict[str, Any]] = None,
    ) -> DocBlock:
        nonlocal block_seq
        block_seq += 1
        p_printed = printed_by_pdf.get(page) or (page - page_offset if page_offset is not None and page > page_offset else None)
        blk = DocBlock(
            block_id=f"B-{doc_no:02d}-{block_seq:05d}",
            doc_no=doc_no,
            role=role,
            subrole=subrole,
            text=text,
            page=page,
            printed_page=p_printed,
            bbox=bbox,
            line_start=line_start,
            line_end=line_end,
            meta=meta or {},
        )
        blocks.append(blk)
        return blk

    first_declared_page = min(anchored_toc.keys()) if anchored_toc else None
    declared_has_chapters = any(_CHAPTER_RE.match(it.title) or _PART_RE.match(it.title) for it in declared_items)

    for pg in raw_pages:
        pno = pg.page
        p_printed = printed_by_pdf.get(pno) or (pno - page_offset if page_offset is not None and pno > page_offset else None)
        page_starts.append(len(lines) + 1)
        lines.append(f"<!-- page {pno} -->")

        # 선언 목차가 이 페이지에 앵커링되어 있으면 최상단에 표준 헤딩 주입
        injected_titles: set[str] = set()
        for dec in anchored_toc.get(pno, []):
            ln_no = len(lines) + 1
            lines.append(f"{'#' * dec.level} {dec.title}")
            heading_events.append((ln_no, dec.level, dec.title, "declared", pno, p_printed, None))
            injected_titles.add(dec.title.lower())
            if not title and dec.level == 1:
                title = dec.title

        page_lines = cleaned_pages[pno - 1]
        # 사이드바 콜아웃(KEYPOINT · ADVICE · 사이드 질문)을 L5 블록으로 분리 (표 내부 제외)
        main_lines, sidebar_callouts = _group_sidebar_callouts(page_lines, pg.tables)

        # 인라인 본문 누적
        para_texts: list[str] = []
        para_boxes: list[list[int]] = []
        para_start_line = 0
        current_role: BlockRole = "paragraph"
        current_subrole = ""

        def flush_para() -> None:
            nonlocal para_texts, para_boxes, para_start_line, current_role, current_subrole
            if not para_texts:
                return
            end_ln = len(lines)
            add_block(
                current_role,
                "\n".join(para_texts),
                pno,
                union_bboxes(para_boxes),
                para_start_line,
                max(para_start_line, end_ln),
                subrole=current_subrole,
            )
            para_texts = []
            para_boxes = []
            para_start_line = 0
            current_role = "paragraph"
            current_subrole = ""

        for ln in main_lines:
            stripped = ln.text.strip()
            if not stripped:
                flush_para()
                lines.append("")
                continue

            # 표 안 텍스트는 뒤의 마크다운 표와 중복되므로 헤딩 승격만 막고 본문은 그대로 유지
            in_table = _is_inside_any_table(ln.bbox, pg.tables)

            # L5 특수 역할 전환: 유의사항 / 사례 / 인라인 콜아웃
            if not in_table and _WARNING_HEADING_RE.match(stripped):
                flush_para()
                para_start_line = len(lines) + 1
                lines.append(stripped)
                current_role = "warning"
                current_subrole = "유의사항"
                para_texts.append(stripped)
                para_boxes.append(ln.bbox)
                continue

            if not in_table and _EXAMPLE_HEADING_RE.match(stripped):
                flush_para()
                para_start_line = len(lines) + 1
                lines.append(stripped)
                current_role = "example"
                current_subrole = "사례"
                para_texts.append(stripped)
                para_boxes.append(ln.bbox)
                continue

            m_callout = _CALLOUT_BADGE_RE.match(stripped) if not in_table else None
            if m_callout:
                flush_para()
                badge = re.sub(r"\s+", "", m_callout.group(1).upper())
                para_start_line = len(lines) + 1
                lines.append(f"> [{badge}] {m_callout.group(2).strip() or stripped}")
                current_role = "callout"
                current_subrole = badge
                para_texts.append(stripped)
                para_boxes.append(ln.bbox)
                continue

            # 인쇄 목차 페이지 자체에서는 본문 헤딩 승격을 하지 않는다 (목차 항목 중복 생성 방지)
            lvl = 0 if (in_table or pno in toc_pages_set) else _line_heading_level(ln, body_size)
            # 선언 목차가 시작되기 전 앞표지/안내 페이지에서는 Part/Chapter 안내 문구가 L1/L2로 오승격되지 않게 차단
            if lvl > 0 and first_declared_page is not None and pno < first_declared_page:
                if lvl <= 2:
                    lvl = 0
            # 선언 목차가 이미 Part/Chapter 골격을 제공하면, 간지 미니목차의 Part/Chapter 나열을 중복 승격하지 않는다
            if lvl in (1, 2) and declared_has_chapters and (_PART_RE.match(stripped) or _CHAPTER_RE.match(stripped)):
                lvl = 0
            # 선언 목차가 이미 이 페이지에 같은 제목을 주입했으면 중복 헤딩 생성 스킵
            if lvl > 0 and any(len(_title_tokens(stripped) & _title_tokens(t)) >= max(1, len(_title_tokens(stripped)) // 2) for t in injected_titles):
                lvl = 0

            if lvl > 0:
                flush_para()
                ln_no = len(lines) + 1
                lines.append(f"{'#' * lvl} {stripped}")
                heading_events.append((ln_no, lvl, stripped, "typography", pno, p_printed, ln.bbox))
                if not title and lvl == 1:
                    title = stripped
            else:
                if not para_texts:
                    para_start_line = len(lines) + 1
                lines.append(stripped)
                para_texts.append(stripped)
                para_boxes.append(ln.bbox)

        flush_para()

        # 사이드바 콜아웃을 페이지 하단에 인용 블록으로 기록 + 정확한 원래 bbox 유지
        for subrole, ctext, cbox in sidebar_callouts:
            c_start = len(lines) + 1
            lines.append(f"> [{subrole}] {ctext}")
            add_block("callout", ctext, pno, cbox, c_start, c_start, subrole=subrole)

        # 표 블록 (+ 정확한 bbox 메타)
        for tb in pg.tables:
            if len(tb.rows) < 2:
                continue
            lines.append("")
            t_start = len(lines) + 1
            caption = f"[표 p{pno}-{tb.index_on_page}]"
            lines.append(caption)
            lines.append("| " + " | ".join(tb.rows[0]) + " |")
            lines.append("|" + "---|" * len(tb.rows[0]))
            for row in tb.rows[1:]:
                lines.append("| " + " | ".join(row) + " |")
            t_end = len(lines)
            lines.append("")
            add_block(
                "table",
                caption + " " + " | ".join(tb.rows[0]),
                pno,
                tb.bbox,
                t_start,
                t_end,
                meta={"caption": caption, "columns": tb.rows[0][:12], "rows": len(tb.rows) - 1, "indexOnPage": tb.index_on_page},
            )

        # 그림 블록 (노이즈 제거된 유의미한 그림 + 정확한 bbox 메타)
        for fig in pg.figures:
            f_line = len(lines) + 1
            target = fig.target or f"pdf-image:p{pno}-{fig.index_on_page}"
            cap = fig.caption or f"p{pno} 이미지 {fig.index_on_page}"
            lines.append(f"![{cap}]({target})")
            add_block(
                "figure",
                cap,
                pno,
                fig.bbox,
                f_line,
                f_line,
                meta={
                    "xref": fig.xref,
                    "widthPx": fig.width_px,
                    "heightPx": fig.height_px,
                    "caption": cap,
                    "target": target,
                },
            )

    doc_title = title or meta_title or fallback_title
    total_lines = len(lines)

    # 표준 계층 트리(L0~L4) 조립 + 블록 귀속 + Stage 4 Linter
    hierarchy, lint_metrics, lint_warnings = _assemble_and_lint_hierarchy(
        doc_no=doc_no,
        rel_path=rel_path,
        doc_title=doc_title,
        total_lines=total_lines,
        total_pages=total_pages,
        heading_events=heading_events,
        blocks=blocks,
        declared_items=declared_items,
        declared_source=declared_source,
        page_offset=page_offset,
    )
    warnings.extend(lint_warnings)

    metrics = {
        "docNo": doc_no,
        "source": rel_path,
        "pages": total_pages,
        "bodyFontSize": body_size,
        "stage0": s0_metrics,
        "stage1": {
            "declaredSource": declared_source,
            "tocPages": sorted(toc_pages_set),
            "declaredCount": len(declared_items),
            "declaredMatched": sum(1 for it in declared_items if it.matched_page is not None),
            "declaredCoverage": round(
                sum(1 for it in declared_items if it.matched_page is not None) / max(len(declared_items), 1), 3
            ) if declared_items else None,
        },
        "stage2": {
            "styleClusters": len(style_clusters),
            "topStyles": style_clusters[:8],
            "blocksByRole": dict(Counter(b.role for b in blocks)),
            "blocksWithBbox": sum(1 for b in blocks if b.bbox is not None),
        },
        "stage4": lint_metrics,
    }
    if tracer is not None:
        tracer.record("hierarchy", "compiled_pdf", metrics=metrics, warnings=warnings)

    return CompiledPdfDoc(
        text="\n".join(lines),
        page_starts=page_starts,
        title=doc_title,
        blocks=blocks,
        hierarchy=hierarchy,
        page_offset=page_offset,
        metrics=metrics,
        warnings=warnings,
    )


# --- 비-PDF 문서 (Markdown · HTML · 평문) 계층 컴파일러 ---------------------------------

def compile_text_hierarchy(
    doc: SourceDoc,
    *,
    tracer: Optional[PipelineTracer] = None,
) -> tuple[list[HierarchyNode], list[DocBlock], dict[str, Any]]:
    """Markdown · HTML · 코드 · 평문 문서를 동일한 L0~L4 표준 계층 AST + L5 블록으로 컴파일한다.

    Stage 3: 제목이 전혀 없는 긴 평문/메모(>= 2500자)는 문단 전환점 기반으로 `origin="synthetic"`
    가상 계층을 강제 주입한다.
    """
    lines = doc.text.split("\n")
    total_lines = len(lines)
    origin_default: HierarchyOrigin = "dom" if doc.kind == "html" else "declared"
    heading_events: list[tuple[int, int, str, HierarchyOrigin, int, Optional[int], Optional[list[int]]]] = []
    blocks: list[DocBlock] = []
    block_seq = 0

    in_fence = False
    fence_start = 0
    fence_lines: list[str] = []
    start_idx = 0
    if lines and lines[0].strip() == "---":
        for k in range(1, min(len(lines), 80)):
            if lines[k].strip() == "---":
                start_idx = k + 1
                break

    para_lines: list[str] = []
    para_start = 0

    def push_block(role: BlockRole, text: str, l_start: int, l_end: int, subrole: str = "") -> None:
        nonlocal block_seq
        cleaned = text.strip()
        if not cleaned:
            return
        block_seq += 1
        blocks.append(DocBlock(
            block_id=f"B-{doc.doc_no:02d}-{block_seq:05d}",
            doc_no=doc.doc_no,
            role=role,
            subrole=subrole,
            text=cleaned,
            page=doc.page_of(l_start),
            line_start=l_start,
            line_end=max(l_start, l_end),
        ))

    def flush_text_para(end_line: int) -> None:
        nonlocal para_lines, para_start
        if para_lines:
            joined = "\n".join(para_lines)
            role: BlockRole = "warning" if _WARNING_HEADING_RE.match(para_lines[0]) else (
                "example" if _EXAMPLE_HEADING_RE.match(para_lines[0]) else "paragraph"
            )
            push_block(role, joined, para_start, end_line)
            para_lines = []
            para_start = 0

    img_md_rx = re.compile(r"^!\[([^\]]*)\]\(([^)]+)\)")
    idx = start_idx
    while idx < total_lines:
        line = lines[idx]
        if _FENCE.match(line):
            if not in_fence:
                flush_text_para(idx)
                in_fence = True
                fence_start = idx + 1
                fence_lines = [line]
            else:
                fence_lines.append(line)
                push_block("code", "\n".join(fence_lines), fence_start, idx + 1)
                in_fence = False
                fence_lines = []
            idx += 1
            continue
        if in_fence:
            fence_lines.append(line)
            idx += 1
            continue

        m = _HEADING_MD.match(line)
        if m:
            flush_text_para(idx)
            lvl = max(1, min(4, len(m.group(1))))
            ttl = re.sub(r"[*_`]", "", m.group(2)).strip()
            heading_events.append((idx + 1, lvl, ttl, origin_default, doc.page_of(idx + 1) or 1, None, None))
            idx += 1
            continue

        stripped = line.strip()
        if not stripped:
            flush_text_para(idx)
            idx += 1
            continue

        # 마크다운 표
        if stripped.startswith("|") and idx + 1 < total_lines and re.match(r"^\s*\|[\s\-:|]+\|\s*$", lines[idx + 1]):
            flush_text_para(idx)
            t_start = idx + 1
            t_lines = [stripped]
            idx += 1
            while idx < total_lines and lines[idx].strip().startswith("|"):
                t_lines.append(lines[idx].strip())
                idx += 1
            push_block("table", "\n".join(t_lines[:20]), t_start, idx)
            continue

        # 인용 / 콜아웃
        if stripped.startswith("> "):
            flush_text_para(idx)
            q_start = idx + 1
            q_lines = [stripped[2:]]
            idx += 1
            while idx < total_lines and lines[idx].strip().startswith(">"):
                q_lines.append(lines[idx].strip().lstrip(">").strip())
                idx += 1
            joined_q = "\n".join(q_lines)
            q_role: BlockRole = "warning" if _WARNING_HEADING_RE.match(q_lines[0]) else "callout"
            push_block(q_role, joined_q, q_start, idx)
            continue

        # 이미지 블록
        im = img_md_rx.match(stripped)
        if im:
            flush_text_para(idx)
            push_block("figure", im.group(1) or im.group(2), idx + 1, idx + 1)
            idx += 1
            continue

        if not para_lines:
            para_start = idx + 1
        para_lines.append(stripped)
        idx += 1

    flush_text_para(total_lines)

    # Stage 3: 완전 무계층 긴 텍스트 문서 → synthetic 가상 계층 주입
    if not heading_events and doc.kind in ("text", "markdown", "html") and len(doc.text) >= 2500:
        heading_events = _synthesize_headings(lines, start_idx)

    hierarchy, lint_metrics, lint_warnings = _assemble_and_lint_hierarchy(
        doc_no=doc.doc_no,
        rel_path=doc.rel_path,
        doc_title=doc.title or doc.rel_path,
        total_lines=total_lines,
        total_pages=len(doc.page_starts) or None,
        heading_events=heading_events,
        blocks=blocks,
        declared_items=[],
        declared_source=origin_default if heading_events else "synthetic",
        page_offset=None,
    )
    metrics = {
        "docNo": doc.doc_no,
        "source": doc.rel_path,
        "kind": doc.kind,
        "nodesTotal": len(hierarchy),
        "stage4": lint_metrics,
    }
    if tracer is not None:
        tracer.record("hierarchy", "compiled_text", metrics=metrics, warnings=lint_warnings)
    return hierarchy, blocks, metrics


def _synthesize_headings(
    lines: list[str],
    start_idx: int,
    target_chars: int = 2400,
) -> list[tuple[int, int, str, HierarchyOrigin, int, Optional[int], Optional[list[int]]]]:
    """Stage 3: 제목이 전무한 평문을 문단 경계로 묶어 `origin="synthetic"` L1 가상 섹션을 만든다."""
    events: list[tuple[int, int, str, HierarchyOrigin, int, Optional[int], Optional[list[int]]]] = []
    acc = 0
    sec_start = start_idx
    sec_no = 0

    def first_meaningful(lo: int, hi: int) -> str:
        for k in range(lo, min(hi, len(lines))):
            t = lines[k].strip()
            if len(t) >= 6:
                return (t[:44] + "…") if len(t) > 44 else t
        return f"구간 {sec_no}"

    for idx in range(start_idx, len(lines)):
        acc += len(lines[idx]) + 1
        if acc >= target_chars and not lines[idx].strip():
            sec_no += 1
            events.append((sec_start + 1, 1, f"[가상 {sec_no}] {first_meaningful(sec_start, idx)}", "synthetic", 1, None, None))
            sec_start = idx + 1
            acc = 0
    if sec_start < len(lines) and any(lines[k].strip() for k in range(sec_start, len(lines))):
        sec_no += 1
        events.append((sec_start + 1, 1, f"[가상 {sec_no}] {first_meaningful(sec_start, len(lines))}", "synthetic", 1, None, None))
    return events


# --- Stage 4: 계층 트리 조립 + 블록 귀속 + Hierarchy Linter ------------------------------

def _assemble_and_lint_hierarchy(
    *,
    doc_no: int,
    rel_path: str,
    doc_title: str,
    total_lines: int,
    total_pages: Optional[int],
    heading_events: list[tuple[int, int, str, HierarchyOrigin, int, Optional[int], Optional[list[int]]]],
    blocks: list[DocBlock],
    declared_items: list[DeclaredTocItem],
    declared_source: str,
    page_offset: Optional[int],
) -> tuple[list[HierarchyNode], dict[str, Any], list[str]]:
    root_id = f"D{doc_no:02d}"
    root = HierarchyNode(
        node_id=root_id,
        doc_no=doc_no,
        level=0,
        parent_id="",
        title=doc_title,
        origin="declared",
        source=rel_path,
        line_start=1,
        line_end=max(1, total_lines),
        page_start=1 if total_pages else None,
        page_end=total_pages,
    )
    nodes: list[HierarchyNode] = [root]
    by_id: dict[str, HierarchyNode] = {root_id: root}

    # 스택 기반 트리 구축 + 레벨 점프 자동 보정(예: L0 → L3 은 L1/L2 로 끌어올리지 않고 직전 유효 부모에 부착, 점프 기록)
    stack: list[HierarchyNode] = [root]
    child_counters: Counter[str] = Counter()
    level_jumps = 0

    for idx, (line_no, raw_level, ttl, origin, page, printed_page, bbox) in enumerate(heading_events):
        lvl = max(1, min(4, raw_level))
        while len(stack) > 1 and stack[-1].level >= lvl:
            stack.pop()
        parent = stack[-1]
        if lvl > parent.level + 1:
            level_jumps += 1
        child_counters[parent.node_id] += 1
        seq = child_counters[parent.node_id]
        prefix = {1: "P", 2: "C", 3: "S", 4: "U"}.get(lvl, "N")
        node_id = f"{parent.node_id}.{prefix}{seq:02d}"

        # 끝 줄은 뒤이어 같거나 상위 레벨이 나올 때 갱신
        node = HierarchyNode(
            node_id=node_id,
            doc_no=doc_no,
            level=lvl,
            parent_id=parent.node_id,
            title=ttl,
            origin=origin,
            source=rel_path,
            line_start=line_no,
            line_end=max(line_no, total_lines),
            page_start=page if total_pages else None,
            page_end=total_pages,
            printed_page_start=printed_page,
            bbox=bbox,
        )
        # 이전 형제 / 닫힌 브랜치들의 line_end · page_end 를 현재 헤딩 직전으로 닫는다
        for prev in reversed(nodes[1:]):
            if prev.line_end == max(1, total_lines) and prev.level >= lvl and prev.line_start < line_no:
                prev.line_end = max(prev.line_start, line_no - 1)
                if total_pages and page:
                    prev.page_end = max(prev.page_start or 1, page if page == prev.page_start else page - 1)
            elif prev.level < lvl:
                break

        parent.children_ids.append(node_id)
        nodes.append(node)
        by_id[node_id] = node
        stack.append(node)

    # 부모 노드의 line_end / page_end 가 자식들을 모두 포함하도록 상향 보정
    for node in reversed(nodes):
        for cid in node.children_ids:
            ch = by_id[cid]
            if ch.line_end > node.line_end:
                node.line_end = ch.line_end
            if ch.page_end and (node.page_end is None or ch.page_end > node.page_end):
                node.page_end = ch.page_end

    # 모든 L5 DocBlock 을 가장 깊은(가장 구체적인) 계층 노드에 귀속시킨다 (고아 블록 0건 불변식)
    # 줄 범위 기준으로 가장 좁은(가장 깊은) 노드를 이진/선형 매칭
    sorted_by_depth = sorted(nodes, key=lambda n: (-n.level, n.line_start))
    orphan_blocks = 0
    for blk in blocks:
        owner = root
        for cand in sorted_by_depth:
            if cand.line_start <= blk.line_start <= cand.line_end:
                owner = cand
                break
        blk.node_id = owner.node_id
        owner.block_counts[blk.role] = owner.block_counts.get(blk.role, 0) + 1
        if owner is root and len(nodes) > 1 and blk.line_start > nodes[1].line_start:
            orphan_blocks += 1

    # Stage 4 Linter 지표 산출
    by_level = Counter(f"L{n.level}" for n in nodes)
    leaf_nodes = [n for n in nodes if not n.children_ids and n.level > 0]
    oversized_leaves = [
        {"nodeId": n.node_id, "title": n.title[:50], "pages": (n.page_end - n.page_start + 1) if (n.page_start and n.page_end) else 0}
        for n in leaf_nodes
        if n.page_start and n.page_end and (n.page_end - n.page_start + 1) > 35
    ]

    warnings: list[str] = []
    if declared_items:
        unmatched = [it.title for it in declared_items if it.matched_page is None]
        if unmatched:
            warnings.append(f"선언 목차 미매칭 {len(unmatched)}건: {', '.join(unmatched[:5])}")
    if orphan_blocks > 0:
        warnings.append(f"고아 블록 {orphan_blocks}건")
    if oversized_leaves:
        warnings.append(f"비대 리프 노드(>35p) {len(oversized_leaves)}건: {oversized_leaves[0]['title']}")

    lint_metrics = {
        "nodesByLevel": dict(by_level),
        "levelJumps": level_jumps,
        "orphanBlocks": orphan_blocks,
        "oversizedLeaves": len(oversized_leaves),
        "oversizedSamples": oversized_leaves[:5],
        "linterPassed": orphan_blocks == 0,
    }
    return nodes, lint_metrics, warnings


def node_for_line(hierarchy: list[HierarchyNode], line_no: int) -> Optional[HierarchyNode]:
    """주어진 원문 줄 번호를 포함하는 가장 깊은 표준 계층 노드를 돌려준다."""
    best: Optional[HierarchyNode] = None
    for n in hierarchy:
        if n.line_start <= line_no <= n.line_end:
            if best is None or n.level >= best.level:
                best = n
    return best


def ancestor_path(hierarchy: list[HierarchyNode], node_id: str) -> list[str]:
    by_id = {n.node_id: n for n in hierarchy}
    cur = by_id.get(node_id)
    out: list[str] = []
    while cur is not None and cur.level > 0:
        out.append(cur.title)
        cur = by_id.get(cur.parent_id)
    out.reverse()
    return out
