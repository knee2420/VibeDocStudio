"""원문 수집 · 정규화 — 형식이 무엇이든 "표준 계층 AST + L5 공간 블록 + 정규화 마크다운"으로 바꾼다.

정규화 규칙 (뒤 단계가 형식을 몰라도 되게):
- PDF: PyMuPDF `get_text("dict")` 로 폰트 · 볼드 · bbox 보존 → `hierarchy.compile_pdf_document()` 로
  반복 머리글/꼬리글 제거, 인쇄쪽 오프셋 산출, 선언 목차 앵커링, L5 콜아웃/유의사항/표/그림 격리.
  반복 로고 · 미세 장식선 이미지를 걸러내고 유의미한 그림만 `bbox` · `xref` 와 함께 보존한다.
- HTML / 웹페이지 / `.vclip`: 내비게이션/푸터 정화 + `<aside>`/`<blockquote>` 콜아웃 보존 + DOM 헤딩 계층.
- 마크다운 · 텍스트 · 코드: 원문 줄 보존 (무계층 긴 평문은 Stage 3 synthetic 계층).
"""
from __future__ import annotations

import fnmatch
import hashlib
import html
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable, Optional

from docstruct_engine.acquire import doc_text
from harness_kit import packs

from .contracts import DocBlock, HierarchyNode, ScopeProfile, SourceDoc
from .hierarchy import (
    RawPdfFigure,
    RawPdfLine,
    RawPdfPage,
    RawPdfTable,
    compile_pdf_document,
    compile_text_hierarchy,
)
from .trace import PipelineTracer

logger = logging.getLogger(__name__)

MARKDOWN_EXT = {".md", ".markdown", ".mdx", ".rst"}
TEXT_EXT = {".txt", ".text", ".log", ".csv", ".tsv"}
DATA_EXT = {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg"}
HTML_EXT = {".html", ".htm"}
PDF_EXT = {".pdf"}
#: PDF · 오피스 원본 파일 크기 안전선 = 본문 상한 × 이 배수 (그림이 많은 1,000~2,000p 문서도 수용)
_CONTAINER_RAW_FACTOR = 16
CODE_EXT = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt", ".cs",
    ".c", ".h", ".cpp", ".hpp", ".rb", ".php", ".swift", ".scala", ".sql", ".sh", ".ps1", ".css", ".scss",
}
WEB_KIND = "html"
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"}
DEFAULT_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next", ".turbo", ".cache"}

_LEX = packs.data("resource:index/lexicon.ko.json")
_FIG_CAPTION = packs.compile_rx(_LEX["figCaption"])


@dataclass
class IngestReport:
    docs: list[SourceDoc] = field(default_factory=list)
    #: 색인하지 못한 파일과 이유 — 품질 보고서의 커버리지 항목이 된다
    skipped: list[dict[str, str]] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    #: PDF 그림 노이즈 필터 통계 등
    metrics: dict[str, Any] = field(default_factory=dict)


def ingest_sources(
    source_paths: Iterable[str],
    profile: ScopeProfile,
    *,
    tracer: Optional[PipelineTracer] = None,
) -> IngestReport:
    report = IngestReport()
    files: list[tuple[str, Path]] = []
    url_docs: list[tuple[str, str, str]] = []
    direct_files: set[str] = set()

    for raw in source_paths:
        if not raw:
            continue
        if re.match(r"^https?://", raw, re.I):
            try:
                url_docs.append(_fetch_url(raw, profile.max_file_bytes))
            except Exception as exc:
                report.skipped.append({"path": raw, "reason": f"가져오기 실패: {exc}"})
            continue
        root = Path(raw)
        if not root.exists():
            report.skipped.append({"path": raw, "reason": "경로가 없습니다"})
            continue
        if root.is_file():
            files.append((root.name, root))
            direct_files.add(root.name)
            continue
        prefix = root.name
        for path in sorted(root.rglob("*"), key=lambda p: natural_key(str(p.relative_to(root)))):
            if not path.is_file():
                continue
            rel_parts = path.relative_to(root).parts
            rel_inner = path.relative_to(root).as_posix()
            if any(part in DEFAULT_SKIP_DIRS for part in rel_parts[:-1]) and not profile.include:
                continue
            if any(part.lower().endswith(".kdeck") or part.lower().endswith(".kdeck.building") for part in rel_parts[:-1]):
                continue
            vclip_idx = next((i for i, p in enumerate(rel_parts[:-1]) if p.lower().endswith(".vclip")), None)
            if vclip_idx is not None:
                inner_tail = rel_parts[vclip_idx + 1 :]
                if inner_tail != ("content.md",) and not (len(inner_tail) >= 2 and inner_tail[0].lower() == "assets"):
                    continue
            files.append((f"{prefix}/{rel_inner}", path))

    files.sort(key=lambda item: natural_key(item[0]))
    doc_no = 0
    raw_images_total = 0
    filtered_images_total = 0

    for rel, path in files:
        if not _in_scope(rel, profile):
            continue
        ext = path.suffix.lower()
        if ext in IMAGE_EXT:
            # 단독 이미지 파일을 직접 승격한 경우에만 시각 자산 문서로 색인하고,
            # 폴더 안 부속 이미지는 기존 계약대로 unindexedImages 로 보고한다.
            if rel in direct_files and len(files) == 1:
                doc_no += 1
                cap = path.stem
                text = f"# {cap}\n\n![{cap}]({rel})\n"
                blk = DocBlock(
                    block_id=f"B-{doc_no:02d}-00001",
                    doc_no=doc_no,
                    role="figure",
                    text=cap,
                    page=1,
                    bbox=[0, 0, 1000, 1000],
                    line_start=3,
                    line_end=3,
                    meta={"caption": cap, "target": rel, "absPath": str(path.resolve())},
                )
                sdoc = SourceDoc(
                    doc_no=doc_no,
                    rel_path=rel,
                    kind="image",
                    text=text,
                    sha=hashlib.sha1(path.read_bytes()).hexdigest(),
                    page_starts=(1,),
                    title=cap,
                    source_path=str(path.resolve()),
                    blocks=[blk],
                )
                sdoc.hierarchy, _, _ = compile_text_hierarchy(sdoc, tracer=tracer)
                report.docs.append(sdoc)
                continue
            report.images.append(rel)
            continue
        try:
            size = path.stat().st_size
        except OSError as exc:
            report.skipped.append({"path": rel, "reason": f"읽기 실패: {exc}"})
            continue
        container = ext in PDF_EXT or ext in doc_text.CONVERTERS
        if size > profile.max_file_bytes * (_CONTAINER_RAW_FACTOR if container else 1):
            report.skipped.append({"path": rel, "reason": f"용량 초과 ({size // 1024}KB)"})
            continue

        if ext in PDF_EXT:
            try:
                doc_no += 1
                sdoc, fig_stats = _ingest_pdf(doc_no, rel, path, profile, tracer=tracer)
                raw_images_total += fig_stats["rawImages"]
                filtered_images_total += fig_stats["filteredNoiseImages"]
            except Exception as exc:
                doc_no -= 1
                logger.warning("[knowledge] PDF 정규화 실패 %s: %s", rel, exc)
                report.skipped.append({"path": rel, "reason": f"해석 실패: {exc}"})
                continue
            if not sdoc.text.strip():
                doc_no -= 1
                report.skipped.append({"path": rel, "reason": "본문 없음"})
                continue
            report.docs.append(sdoc)
            continue

        try:
            normalized = _normalize_non_pdf(path, ext)
        except Exception as exc:
            logger.warning("[knowledge] 정규화 실패 %s: %s", rel, exc)
            report.skipped.append({"path": rel, "reason": f"해석 실패: {exc}"})
            continue
        if normalized is None:
            report.skipped.append({"path": rel, "reason": "지원하지 않는 형식(바이너리)"})
            continue
        kind, text, page_starts, title = normalized
        if container and len(text.encode("utf-8")) > profile.max_file_bytes:
            report.skipped.append({"path": rel, "reason": f"본문 용량 초과 ({len(text.encode('utf-8')) // 1024}KB)"})
            continue
        if not text.strip():
            report.skipped.append({"path": rel, "reason": "본문 없음"})
            continue
        doc_no += 1
        sdoc = SourceDoc(
            doc_no=doc_no,
            rel_path=rel,
            kind=kind,
            text=text,
            sha=hashlib.sha1(text.encode("utf-8")).hexdigest(),
            page_starts=tuple(page_starts),
            title=title or Path(rel).stem,
            source_path=str(path.resolve()),
        )
        sdoc.hierarchy, sdoc.blocks, _ = compile_text_hierarchy(sdoc, tracer=tracer)
        report.docs.append(sdoc)

    for rel, text, title in url_docs:
        doc_no += 1
        sdoc = SourceDoc(
            doc_no=doc_no,
            rel_path=rel,
            kind=WEB_KIND,
            text=text,
            sha=hashlib.sha1(text.encode("utf-8")).hexdigest(),
            title=title or rel,
        )
        sdoc.hierarchy, sdoc.blocks, _ = compile_text_hierarchy(sdoc, tracer=tracer)
        report.docs.append(sdoc)

    report.metrics = {
        "docs": len(report.docs),
        "skipped": len(report.skipped),
        "rawPdfImages": raw_images_total,
        "filteredNoiseImages": filtered_images_total,
    }
    return report


def _fetch_url(url: str, max_bytes: int) -> tuple[str, str, str]:
    import urllib.parse
    import urllib.request

    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("http(s) 주소만 가져올 수 있습니다")
    req = urllib.request.Request(url, headers={"User-Agent": "VibeDocStudio-AutoIndex/2.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310
        body = resp.read(max_bytes + 1)
        charset = resp.headers.get_content_charset() or "utf-8"
    if len(body) > max_bytes:
        raise ValueError("용량 초과")
    text = body.decode(charset, errors="replace")
    md, title = html_to_markdown(text) if "<" in text[:2000] else (text, "")
    rel = f"web/{parsed.netloc}{parsed.path.rstrip('/') or '/index'}"
    return rel, md, title


def natural_key(text: str) -> list[object]:
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", text)]


def _in_scope(rel: str, profile: ScopeProfile) -> bool:
    if profile.include and not any(fnmatch.fnmatch(rel, pat) for pat in profile.include):
        return False
    return not any(fnmatch.fnmatch(rel, pat) for pat in profile.exclude)


def _normalize_non_pdf(path: Path, ext: str) -> Optional[tuple[str, str, list[int], str]]:
    if ext in doc_text.CONVERTERS:
        rendered = doc_text.render(str(path))
        return rendered.kind, rendered.text, rendered.page_starts, rendered.title
    raw = path.read_bytes()
    if b"\x00" in raw[:4096]:
        return None
    text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    if ext in HTML_EXT or (ext in MARKDOWN_EXT | TEXT_EXT and _looks_like_html(text)):
        md, title = html_to_markdown(text)
        return "html", md, [], title
    if ext in MARKDOWN_EXT:
        return "markdown", text, [], _frontmatter_title(text)
    if ext in CODE_EXT:
        return "code", text, [], path.name
    if ext in DATA_EXT:
        return "data", text, [], path.name
    if ext in TEXT_EXT or not ext:
        return "text", text, [], ""
    if _printable_ratio(text[:4000]) > 0.95:
        return "text", text, [], ""
    return None


def _printable_ratio(sample: str) -> float:
    if not sample:
        return 0.0
    ok = sum(1 for ch in sample if ch.isprintable() or ch in "\n\t")
    return ok / len(sample)


def _looks_like_html(text: str) -> bool:
    head = text[:5000].lower()
    return "<!doctype html" in head or ("<html" in head and "</head>" in text.lower())


def _frontmatter_title(text: str) -> str:
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if match:
        t = re.search(r"^title:\s*['\"]?(.+?)['\"]?\s*$", match.group(1), re.M)
        if t:
            return t.group(1).strip()
    h1 = re.search(r"^#\s+(.+)$", text, re.M)
    return h1.group(1).strip() if h1 else ""


# --- PDF 공간 수집 (PyMuPDF dict + 표 bbox + 그림 bbox/노이즈 필터) ---------------------

def _clamp_box(x0: float, y0: float, x1: float, y1: float, w: float, h: float) -> list[int]:
    if w <= 0 or h <= 0:
        return [0, 0, 1000, 1000]
    return [
        max(0, min(1000, int(round(y0 / h * 1000)))),
        max(0, min(1000, int(round(x0 / w * 1000)))),
        max(0, min(1000, int(round(y1 / h * 1000)))),
        max(0, min(1000, int(round(x1 / w * 1000)))),
    ]


def _cluster_coords(vals: list[float], tol: float = 4.0) -> list[float]:
    if not vals:
        return []
    s = sorted(vals)
    clusters: list[list[float]] = [[s[0]]]
    for v in s[1:]:
        if v - clusters[-1][-1] <= tol:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [sum(c) / len(c) for c in clusters]


def _extract_tables_fast(
    page: Any,
    p_lines: list[RawPdfLine],
    pw: float,
    ph: float,
    page_no: int,
) -> list[RawPdfTable]:
    """초고속 벡터 괘선 격자 기반 표 추출기 (1,000~2,000p PDF 에서도 장당 ~2ms).

    이미 추출한 `p_lines` 와 `page.get_drawings()` 만으로 연결된 표 영역(수평 괘선 ≥ 3 · 수직 괘선 ≥ 2)을
    찾아 셀 좌표에 텍스트를 배치한다. 고밀도 벡터 일러스트(>3500 items)는 즉시 건너뛴다.
    """
    try:
        drawings = page.get_drawings()
    except Exception:
        return []
    if not drawings:
        return []

    y_min_body, y_max_body = ph * 0.07, ph * 0.93
    h_segs: list[tuple[float, float, float]] = []  # (y, x0, x1)
    v_segs: list[tuple[float, float, float]] = []  # (x, y0, y1)
    total_items = 0

    for d in drawings:
        items = d.get("items") or ()
        total_items += len(items)
        if total_items > 4500:
            return []
        for it in items:
            op = it[0]
            if op == "re":
                r = it[1]
                if r.y1 < y_min_body or r.y0 > y_max_body:
                    continue
                if r.width >= 24 and r.height >= 9:
                    h_segs.append((r.y0, r.x0, r.x1))
                    h_segs.append((r.y1, r.x0, r.x1))
                    v_segs.append((r.x0, r.y0, r.y1))
                    v_segs.append((r.x1, r.y0, r.y1))
                elif r.height <= 3.0 and r.width >= 40:
                    h_segs.append(((r.y0 + r.y1) / 2, r.x0, r.x1))
                elif r.width <= 3.0 and r.height >= 14:
                    v_segs.append(((r.x0 + r.x1) / 2, r.y0, r.y1))
            elif op == "l":
                p1, p2 = it[1], it[2]
                y0, y1 = min(p1.y, p2.y), max(p1.y, p2.y)
                x0, x1 = min(p1.x, p2.x), max(p1.x, p2.x)
                if y1 < y_min_body or y0 > y_max_body:
                    continue
                if (y1 - y0) <= 2.5 and (x1 - x0) >= 40:
                    h_segs.append(((y0 + y1) / 2, x0, x1))
                elif (x1 - x0) <= 2.5 and (y1 - y0) >= 14:
                    v_segs.append(((x0 + x1) / 2, y0, y1))

    if len(h_segs) < 3:
        return []

    # 수직 방향으로 겹치거나 근접한 수평선들을 표 후보 그룹으로 묶는다
    h_segs.sort(key=lambda s: s[0])
    bands: list[list[tuple[float, float, float]]] = []
    for seg in h_segs:
        placed = False
        for band in reversed(bands):
            by0 = min(s[0] for s in band)
            by1 = max(s[0] for s in band)
            bx0 = min(s[1] for s in band)
            bx1 = max(s[2] for s in band)
            if seg[0] <= by1 + 48 and not (seg[2] < bx0 - 12 or seg[1] > bx1 + 12):
                band.append(seg)
                placed = True
                break
        if not placed:
            bands.append([seg])

    out: list[RawPdfTable] = []
    t_idx = 0
    for band in bands:
        ys = _cluster_coords([s[0] for s in band], tol=4.0)
        if len(ys) < 3:
            continue
        tx0 = min(s[1] for s in band)
        tx1 = max(s[2] for s in band)
        ty0, ty1 = ys[0], ys[-1]
        if (tx1 - tx0) < pw * 0.28 or (ty1 - ty0) < ph * 0.035:
            continue

        # 이 표 영역 안에 속하는 수직선으로 열 경계 구성
        v_in = [vx for vx, vy0, vy1 in v_segs if tx0 - 6 <= vx <= tx1 + 6 and vy1 >= ty0 - 6 and vy0 <= ty1 + 6]
        xs = _cluster_coords([tx0, *v_in, tx1], tol=5.0)
        if len(xs) < 3:
            # 수직선이 생략된 오픈형 표(예: 486p 가이드의 가로선 표)는 내부 줄의 x0 클러스터로 열을 복원
            nb_y0, nb_x0, nb_y1, nb_x1 = _clamp_box(tx0, ty0, tx1, ty1, pw, ph)
            in_lines = [
                ln for ln in p_lines
                if nb_y0 - 4 <= (ln.bbox[0] + ln.bbox[2]) / 2 <= nb_y1 + 4
                and nb_x0 - 6 <= (ln.bbox[1] + ln.bbox[3]) / 2 <= nb_x1 + 6
            ]
            if len(in_lines) < 4:
                continue
            x_starts = _cluster_coords([ln.bbox[1] / 1000.0 * pw for ln in in_lines], tol=18.0)
            if len(x_starts) < 2:
                continue
            xs = [*x_starts, tx1]
        if len(xs) < 3 or len(xs) > 16 or len(ys) > 65:
            continue

        n_rows = len(ys) - 1
        n_cols = len(xs) - 1
        grid: list[list[list[str]]] = [[[] for _ in range(n_cols)] for _ in range(n_rows)]

        nb_y0, nb_x0, nb_y1, nb_x1 = _clamp_box(tx0, ty0, tx1, ty1, pw, ph)
        for ln in p_lines:
            cy_pt = ((ln.bbox[0] + ln.bbox[2]) / 2000.0) * ph
            cx_pt = ((ln.bbox[1] + ln.bbox[3]) / 2000.0) * pw
            if not (ty0 - 3 <= cy_pt <= ty1 + 3 and tx0 - 4 <= cx_pt <= tx1 + 4):
                continue
            r_i = next((r for r in range(n_rows) if ys[r] - 3 <= cy_pt <= ys[r + 1] + 3), None)
            c_i = next((c for c in range(n_cols) if xs[c] - 4 <= cx_pt <= xs[c + 1] + 4), None)
            if r_i is not None and c_i is not None:
                grid[r_i][c_i].append(ln.text.strip())

        rows = [[" ".join(cell).strip() for cell in row] for row in grid]
        rows = [r for r in rows if any(r)]
        non_empty_cols = [c for c in range(n_cols) if any(r[c] for r in rows)]
        if len(rows) < 2 or len(non_empty_cols) < 2:
            continue
        rows = [[r[c] for c in non_empty_cols] for r in rows]
        t_idx += 1
        out.append(RawPdfTable(
            page=page_no,
            bbox=[nb_y0, nb_x0, nb_y1, nb_x1],
            rows=rows,
            index_on_page=t_idx,
        ))
    return out


def _ingest_pdf(
    doc_no: int,
    rel_path: str,
    path: Path,
    profile: ScopeProfile,
    *,
    tracer: Optional[PipelineTracer] = None,
) -> tuple[SourceDoc, dict[str, int]]:
    import pymupdf  # PyMuPDF

    raw_pages: list[RawPdfPage] = []
    xref_pages: Counter[int] = Counter()
    dim_pages: Counter[tuple[int, int]] = Counter()
    raw_image_entries: list[tuple[int, int, int, int, list[int], float, float]] = []
    dict_flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES

    with pymupdf.open(path) as pdf:
        meta_title = (pdf.metadata or {}).get("title") or ""
        embedded_toc = pdf.get_toc() or []
        n_pages = len(pdf)

        for page_no, page in enumerate(pdf, start=1):
            pw, ph = float(page.rect.width or 1.0), float(page.rect.height or 1.0)
            p_lines: list[RawPdfLine] = []
            try:
                pdict = page.get_text("dict", flags=dict_flags)
            except Exception:
                pdict = {}

            for blk in pdict.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                for ln in blk.get("lines", []):
                    spans = ln.get("spans", [])
                    if not spans:
                        continue
                    text = "".join(s.get("text", "") for s in spans).rstrip()
                    if not text.strip():
                        continue
                    dom = max(spans, key=lambda s: len(s.get("text", "")))
                    sz = float(dom.get("size") or 10.0)
                    flags = int(dom.get("flags") or 0)
                    font = str(dom.get("font") or "")
                    bold = bool(flags & 16) or ("bold" in font.lower()) or font.endswith("-B") or font.endswith("B")
                    lb = ln.get("bbox") or (0, 0, pw, ph)
                    p_lines.append(RawPdfLine(
                        page=page_no,
                        text=text,
                        bbox=_clamp_box(lb[0], lb[1], lb[2], lb[3], pw, ph),
                        size=sz,
                        bold=bold,
                        font=font,
                        color=int(dom.get("color") or 0),
                    ))

            # 표 + bbox (초고속 괘선 격자 추출기 — 2,000p 대용량 문서도 선형 속도 보장)
            p_tables = _extract_tables_fast(page, p_lines, pw, ph, page_no)

            # 그림 후보 수집 (get_image_info 한 번에 xref + bbox + 크기 취득)
            seen_xrefs_on_page: set[int] = set()
            seen_dims_on_page: set[tuple[int, int]] = set()
            try:
                infos = page.get_image_info(xrefs=True)
            except Exception:
                infos = []
            for info in infos:
                xref = int(info.get("xref") or 0)
                w_px, h_px = int(info.get("width") or 0), int(info.get("height") or 0)
                ib = info.get("bbox")
                if ib and len(ib) >= 4:
                    bbox = _clamp_box(ib[0], ib[1], ib[2], ib[3], pw, ph)
                    rw, rh = abs(float(ib[2]) - float(ib[0])), abs(float(ib[3]) - float(ib[1]))
                else:
                    bbox = [0, 0, 1000, 1000]
                    rw, rh = float(w_px), float(h_px)
                raw_image_entries.append((page_no, xref, w_px, h_px, bbox, rw, rh))
                if xref:
                    seen_xrefs_on_page.add(xref)
                seen_dims_on_page.add((round(rw / 8) * 8, round(rh / 8) * 8))

            xref_pages.update(seen_xrefs_on_page)
            dim_pages.update(seen_dims_on_page)

            raw_pages.append(RawPdfPage(
                page=page_no,
                width_pt=pw,
                height_pt=ph,
                lines=p_lines,
                tables=p_tables,
                figures=[],
            ))

    # 그림 노이즈 필터링:
    # - 4쪽 이상 문서에서 반복 출현하는 로고/배경(>= max(4, 12%)) 제거
    # - 미세 장식선 / 초소형 아이콘(렌더 폭 < 28pt 또는 높이 < 24pt, 종횡비 > 14) 제거
    rep_threshold = max(4, int(n_pages * 0.12)) if n_pages >= 4 else 9999
    filtered_noise = 0
    figs_by_page: dict[int, list[RawPdfFigure]] = {}

    for page_no, xref, w_px, h_px, bbox, rw, rh in raw_image_entries:
        aspect = max(rw / max(rh, 0.1), rh / max(rw, 0.1))
        dim_key = (round(rw / 8) * 8, round(rh / 8) * 8)
        is_repeated = xref_pages[xref] >= rep_threshold or (dim_pages[dim_key] >= rep_threshold and rw < 180 and rh < 120)
        is_tiny_or_line = (rw < 28 or rh < 24 or aspect > 14.0) and n_pages >= 3
        is_header_footer_decor = (bbox[2] < 95 or bbox[0] > 905) and rh < 70 and n_pages >= 4
        if is_repeated or is_tiny_or_line or is_header_footer_decor:
            filtered_noise += 1
            continue
        lst = figs_by_page.setdefault(page_no, [])
        idx_on_page = len(lst) + 1
        lst.append(RawPdfFigure(
            page=page_no,
            bbox=bbox,
            xref=xref,
            width_px=w_px,
            height_px=h_px,
            index_on_page=idx_on_page,
            target=f"pdf-image:p{page_no}-{idx_on_page}",
        ))

    # 각 페이지 그림에 가장 가까운 캡션(`그림 N ...` 또는 `<... 사례/양식>`) 매칭
    for pg in raw_pages:
        figs = figs_by_page.get(pg.page, [])
        if not figs:
            continue
        fig_caps = [ln.text.strip() for ln in pg.lines if _FIG_CAPTION.match(ln.text.strip())]
        for i, fig in enumerate(figs):
            if i < len(fig_caps):
                fig.caption = fig_caps[i]
            else:
                # 그림 바로 위(y 차이 <= 65)에 있는 짧은 라벨을 캡션 후보로 연결
                above = [
                    ln for ln in pg.lines
                    if 0 <= fig.bbox[0] - ln.bbox[2] <= 65
                    and len(ln.text.strip()) <= 55
                    and abs(((ln.bbox[1] + ln.bbox[3]) / 2) - ((fig.bbox[1] + fig.bbox[3]) / 2)) <= 220
                ]
                if above:
                    best_ln = min(above, key=lambda l: fig.bbox[0] - l.bbox[2])
                    fig.caption = best_ln.text.strip()
                else:
                    fig.caption = f"p{pg.page} 이미지 {fig.index_on_page}"
        pg.figures = figs

    compiled = compile_pdf_document(
        doc_no=doc_no,
        rel_path=rel_path,
        raw_pages=raw_pages,
        embedded_toc=embedded_toc,
        meta_title=meta_title,
        fallback_title=Path(rel_path).stem,
        tracer=tracer,
    )

    if len(compiled.text.encode("utf-8")) > profile.max_file_bytes:
        raise ValueError(f"본문 용량 초과 ({len(compiled.text.encode('utf-8')) // 1024}KB)")

    sdoc = SourceDoc(
        doc_no=doc_no,
        rel_path=rel_path,
        kind="pdf",
        text=compiled.text,
        sha=hashlib.sha1(compiled.text.encode("utf-8")).hexdigest(),
        page_starts=tuple(compiled.page_starts),
        title=compiled.title,
        source_path=str(path.resolve()),
        blocks=compiled.blocks,
        hierarchy=compiled.hierarchy,
        page_offset=compiled.page_offset,
        raw_meta={
            **compiled.metrics,
            "rawImages": len(raw_image_entries),
            "filteredNoiseImages": filtered_noise,
            "keptFigures": len(raw_image_entries) - filtered_noise,
        },
    )
    return sdoc, {"rawImages": len(raw_image_entries), "filteredNoiseImages": filtered_noise}


# --- HTML / 웹페이지 --------------------------------------------------------------------

class _HtmlToMarkdown(HTMLParser):
    """내비게이션/푸터 노이즈를 정화하고 시맨틱 계층(h1~h6) · 표 · 그림 · 콜아웃을 살린다."""

    SKIP = {"script", "style", "noscript", "svg", "head", "template", "iframe", "nav", "footer"}
    BLOCK = {"p", "div", "section", "article", "main", "header", "br", "li", "tr", "blockquote", "aside", "pre"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.buf: list[str] = []
        self.skip_depth = 0
        self.in_title = False
        self.title = ""
        self._heading: Optional[int] = None
        self._table: Optional[list[list[str]]] = None
        self._row: Optional[list[str]] = None
        self._cell: Optional[list[str]] = None
        self._pre = False
        self._blockquote = False

    def _flush(self) -> None:
        text = re.sub(r"[ \t]+", " ", "".join(self.buf)).strip()
        self.buf = []
        if not text:
            return
        if self._heading:
            self.out.append(f"{'#' * self._heading} {text}")
        elif self._blockquote:
            self.out.append(f"> {text}")
        else:
            self.out.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "title":
            self.in_title = True
            return
        if self.skip_depth:
            if t in self.SKIP:
                self.skip_depth += 1
            return
        cls_id = f"{attr_map.get('class', '')} {attr_map.get('id', '')}".lower()
        if t in self.SKIP or (t in ("div", "aside") and any(k in cls_id for k in ("sidebar", "breadcrumb", "cookie", "navbar", "footer"))):
            self.skip_depth += 1
            return
        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._flush()
            self._heading = int(t[1])
        elif t == "pre":
            self._flush()
            self._pre = True
            self.out.append("```")
        elif t in ("blockquote", "aside"):
            self._flush()
            self._blockquote = True
        elif t == "table":
            self._flush()
            self._table = []
        elif t == "tr" and self._table is not None:
            self._row = []
        elif t in ("td", "th") and self._row is not None:
            self._cell = []
        elif t == "img":
            src = attr_map.get("src") or attr_map.get("data-src") or ""
            alt = (attr_map.get("alt") or attr_map.get("title") or "").strip()
            if src and not src.startswith("data:"):
                self._flush()
                self.out.append(f"![{alt or 'image'}]({src})")
        elif t == "li":
            self._flush()
            self.buf.append("- ")
        elif t == "br":
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self.in_title = False
            return
        if self.skip_depth:
            if t in self.SKIP:
                self.skip_depth = max(0, self.skip_depth - 1)
            return
        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._flush()
            self._heading = None
        elif t == "pre":
            text = "".join(self.buf).strip("\n")
            self.buf = []
            if text:
                self.out.append(text)
            self.out.append("```")
            self._pre = False
        elif t in ("blockquote", "aside"):
            self._flush()
            self._blockquote = False
        elif t in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
        elif t == "tr" and self._row is not None and self._table is not None:
            if any(self._row):
                self._table.append(self._row)
            self._row = None
        elif t == "table" and self._table is not None:
            if self._table:
                cols = max(len(r) for r in self._table)
                norm = [r + [""] * (cols - len(r)) for r in self._table]
                self.out.append("")
                self.out.append("| " + " | ".join(norm[0]) + " |")
                self.out.append("|" + "---|" * cols)
                for row in norm[1:]:
                    self.out.append("| " + " | ".join(row) + " |")
                self.out.append("")
            self._table = None
        elif t in self.BLOCK:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title += data.strip()
            return
        if self.skip_depth:
            return
        if self._cell is not None:
            self._cell.append(data)
            return
        self.buf.append(data)


def html_to_markdown(raw_html: str) -> tuple[str, str]:
    parser = _HtmlToMarkdown()
    parser.feed(html.unescape(raw_html))
    parser._flush()
    return "\n".join(parser.out), parser.title.strip()
