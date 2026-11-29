"""덱을 디스크에 쓴다 — 기계용 JSON 과 사람 · 에이전트용 마크다운을 함께.

    <deck>/deck.json              매니페스트 (스키마 · 원본 · 프로필 · 통계 · 품질 요약)
    <deck>/index.md               루트 인덱스: 지도 · 목차 · 자산 목록 · 라우팅 표 · 가로축
    <deck>/sections/SEC-NN.md     로컬 인덱스: 카드 목록
    <deck>/cards/C-SS-NN.md       카드
    <deck>/archive/<문서>/NNN_<제목>.md   0층 조각 (grep 대상)
    <deck>/{segments,cards,sections,assets,toc,routing,quality}.json

JSON 은 도구(`knowledge.*`)가 읽고, 마크다운은 사람이 읽거나 파일 도구만 가진 에이전트가 읽는다.
두 표현은 같은 빌드에서 함께 나오므로 어긋나지 않는다.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from harness_kit import packs

from .assemble import DeckBuild, TocNode
from .contracts import SCHEMA_VERSION, Card, Segment, SourceDoc

#: 아카이브 파일에서 본문이 시작하는 줄 (프론트매터 7줄 다음)
ARCHIVE_BODY_LINE = 8


def _replace_dir_safe(src: Path, dst: Path, *, retries: int = 8) -> None:
    """Windows Defender · 인덱서 등의 일시적 핸들 락([WinError 5])을 견디며 폴더를 교체한다."""
    delay = 0.15
    for attempt in range(retries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt >= retries - 1:
                raise
            time.sleep(delay)
            delay = min(delay * 1.6, 1.5)


def slugify(text: str, limit: int = 48) -> str:
    slug = re.sub(r"[^\w가-힣]+", "-", text.strip().lower()).strip("-")
    return (slug or "untitled")[:limit]


def assign_archive_paths(docs: list[SourceDoc], segmented: dict[int, tuple[list[Segment], list[str]]]) -> None:
    for doc in docs:
        segs, _ = segmented.get(doc.doc_no, ([], []))
        doc_slug = f"{doc.doc_no:03d}_{slugify(Path(doc.rel_path).with_suffix('').as_posix().replace('/', '_'), 60)}"
        for seg in segs:
            seg.archive_path = f"archive/{doc_slug}/{seg.seq:03d}_{slugify(seg.title, 40)}.md"
            seg.archive_body_line = ARCHIVE_BODY_LINE


def _dump(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _crop_pdf_figures(staging: Path, build: DeckBuild) -> int:
    """유의미한 PDF 그림 자산(`bbox` 있음)을 `figures/<assetId>.png` 로 크롭 저장한다."""
    figs_by_doc: dict[int, list[Any]] = {}
    card_by_id = {c.card_id: c for c in build.cards}
    seg_by_id = {s.segment_id: s for s in build.segments}
    for asset in build.assets:
        if asset.kind != "figure" or asset.bbox is None or asset.anchor.page is None:
            continue
        card = card_by_id.get(asset.card_id)
        seg = seg_by_id.get(card.segment_id) if card else None
        if seg is None or seg.doc_no not in build.source_paths_by_doc:
            continue
        figs_by_doc.setdefault(seg.doc_no, []).append(asset)
    if not figs_by_doc:
        return 0

    try:
        import pymupdf
    except Exception:
        return 0

    cropped = 0
    fig_dir = staging / "figures"
    for doc_no, assets in figs_by_doc.items():
        pdf_path = Path(build.source_paths_by_doc[doc_no])
        if not pdf_path.is_file() or pdf_path.suffix.lower() != ".pdf":
            continue
        try:
            with pymupdf.open(pdf_path) as pdf:
                for asset in assets[:160]:
                    pno = int(asset.anchor.page or 1)
                    if pno < 1 or pno > len(pdf):
                        continue
                    page = pdf[pno - 1]
                    pw, ph = float(page.rect.width or 1.0), float(page.rect.height or 1.0)
                    y0, x0, y1, x1 = asset.bbox
                    clip = pymupdf.Rect(
                        max(0.0, (x0 / 1000.0) * pw - 4),
                        max(0.0, (y0 / 1000.0) * ph - 4),
                        min(pw, (x1 / 1000.0) * pw + 4),
                        min(ph, (y1 / 1000.0) * ph + 4),
                    )
                    if clip.width < 16 or clip.height < 16:
                        continue
                    fig_dir.mkdir(parents=True, exist_ok=True)
                    rel = f"figures/{asset.asset_id}.png"
                    pix = page.get_pixmap(clip=clip, dpi=144)
                    pix.save(str(staging / rel))
                    asset.crop_path = rel
                    cropped += 1
        except Exception:
            continue
    return cropped


def write_deck(
    deck_dir: Path,
    build: DeckBuild,
    manifest: dict[str, Any],
    quality: dict[str, Any],
    *,
    tracer: Any = None,
    enricher: Any = None,
    cache: Any = None,
    language: str = "ko",
    progress: Any = None,
    cancel: Any = None,
) -> None:
    """빌드 결과를 임시 폴더에 다 쓴 뒤 한 번에 바꿔 끼운다 (읽는 쪽이 반쯤 쓴 덱을 보지 않게)."""
    staging = deck_dir.with_name(deck_dir.name + ".building")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)

    cropped_count = _crop_pdf_figures(staging, build)
    if cropped_count and isinstance(manifest.get("stats"), dict):
        manifest["stats"]["croppedFigures"] = cropped_count

    from .synthesize import enrich_figure_summaries
    fig_stats = enrich_figure_summaries(
        build,
        staging,
        enricher=enricher,
        cache=cache,
        language=language,
        tracer=tracer,
        progress=progress,
        cancel=cancel,
    )
    if fig_stats.get("visionFilled") and isinstance(manifest.get("stats"), dict):
        manifest["stats"]["visionSummarizedFigures"] = fig_stats["visionFilled"]

    card_by_segment = {c.segment_id: c for c in build.cards}
    for seg in build.segments:
        card = card_by_segment.get(seg.segment_id)
        front = "\n".join([
            "---",
            f"segment: {seg.segment_id}",
            f"card: {card.card_id if card else ''}",
            f"source: {seg.anchor.source}",
            f"lines: {seg.anchor.line_start}-{seg.anchor.line_end}" + (f" (p.{seg.anchor.page})" if seg.anchor.page else ""),
            f"heading: {' > '.join(seg.heading_path)[:200]}",
            "---",
        ])
        _write(staging / seg.archive_path, f"{front}\n{seg.text}\n")

    _dump(staging / "segments.json", [s.to_dict() for s in build.segments])
    _dump(staging / "cards.json", [c.to_dict() for c in build.cards])
    _dump(staging / "sections.json", [s.to_dict() for s in build.sections])
    _dump(staging / "assets.json", [a.to_dict() for a in build.assets])
    _dump(staging / "toc.json", [n.to_dict() for n in build.toc])
    _dump(staging / "routing.json", build.routing)
    _dump(staging / "quality.json", quality)
    _dump(staging / "hierarchy.json", {
        "schema": SCHEMA_VERSION,
        "pageOffsets": build.page_offsets,
        "nodes": [n.to_dict() for n in build.hierarchy],
    })
    _dump(staging / "blocks.json", [b.to_dict() for b in build.blocks])
    _dump(staging / "synthesis.json", build.synthesis.to_dict())
    _dump(staging / "deck.json", {**manifest, "schema": SCHEMA_VERSION})

    cards_by_id = {c.card_id: c for c in build.cards}
    for card in build.cards:
        _write(staging / "cards" / f"{card.card_id}.md", render_card(card, cards_by_id))
    for sec in build.sections:
        _write(staging / "sections" / f"{sec.section_id}.md", render_section(sec, cards_by_id))
    _write(staging / "index.md", render_root(manifest, build, quality))
    if tracer is not None:
        tracer.write(staging)

    backup = deck_dir.with_name(deck_dir.name + ".old")
    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)
    try:
        if deck_dir.exists():
            _replace_dir_safe(deck_dir, backup)
        _replace_dir_safe(staging, deck_dir)
    except BaseException:
        # 교체 실패 시 이전 빌드 복구 및 임시 staging 폴더 정리 (볼트에 잔여 파일이 남지 않게)
        if not deck_dir.exists() and backup.exists():
            try:
                _replace_dir_safe(backup, deck_dir)
            except OSError:
                pass
        shutil.rmtree(staging, ignore_errors=True)
        raise
    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)


# --- 마크다운 렌더 ----------------------------------------------------------------


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_card(card: Card, cards_by_id: dict[str, Card]) -> str:
    lines = [
        "---",
        f"id: {card.card_id}",
        f"section: {card.section_id}",
        f"source: {card.anchor.source}",
        f"lines: {card.anchor.line_start}-{card.anchor.line_end}",
        f"depth: {card.depth}",
        "---",
        f"# {card.card_id} {card.title}",
        "",
        f"> {' > '.join(card.heading_path)}",
        "",
        "## summary",
        card.summary or "(요약 없음)",
        "",
    ]
    if card.elements:
        lines += ["## elements", "| id | kind | 요소 | 내용 | 위치 |", "|---|---|---|---|---|"]
        for idx, el in enumerate(card.elements, start=1):
            eid = el.element_id or f"E{idx}"
            loc = f"p.{el.page}" if el.page else f"L{el.line or ''}"
            if el.bbox:
                loc += f" `@bbox({','.join(str(x) for x in el.bbox)})`"
            lines.append(f"| {eid} | {_cell(el.kind or el.origin)} | {_cell(el.name)} | {_cell(el.detail)} | {loc} |")
        lines.append("")
    if card.asset_ids:
        lines += ["## 자산", ", ".join(card.asset_ids), ""]
    if card.keywords or card.aliases:
        lines += ["## 키워드", ", ".join([*card.keywords, *card.aliases]), ""]
    if card.questions:
        lines += ["## 이 카드로 답할 수 있는 질문", *[f"- {q}" for q in card.questions], ""]
    if card.cross_links or card.links_out:
        lines += ["## 밖으로"]
        seen_cross: set[str] = set()
        for cl in card.cross_links:
            other = cards_by_id.get(cl.target_card_id)
            prefix = "⚠️ " if cl.relation == "scattered_conflict" else ""
            lines.append(f"- {prefix}[{cl.relation}] [{cl.target_card_id}]({cl.target_card_id}.md) {other.title if other else ''} — {cl.note}")
            seen_cross.add(cl.target_card_id)
        for cid in card.links_out:
            if cid in seen_cross:
                continue
            other = cards_by_id.get(cid)
            lines.append(f"- [{cid}]({cid}.md) {other.title if other else ''}")
        lines.append("")
    lines += ["## 원문", f"- [{card.anchor.label()}](../{card.archive_path})", ""]
    return "\n".join(lines)


def render_section(sec, cards_by_id: dict[str, Card]) -> str:  # noqa: ANN001
    pages_str = (
        f"p.{sec.pages[0]}-{sec.pages[1]}" if sec.pages and len(sec.pages) == 2 and sec.pages[0] != sec.pages[1]
        else (f"p.{sec.pages[0]}" if sec.pages else "")
    )
    lines = [
        "---",
        f"id: {sec.section_id}",
        f"source: {sec.source}",
        f"cards: {len(sec.card_ids)}",
        *([f"nodeId: {sec.node_id}"] if sec.node_id else []),
        *([f"pages: {pages_str}"] if pages_str else []),
        "---",
        f"# {sec.section_id} {sec.title}",
        "",
        "## 이 섹션은",
        sec.judgment or sec.description or "(요약 없음)",
        "",
        f"키워드: {', '.join(sec.keywords)}" if sec.keywords else "",
        f"관련 섹션(가로축): {', '.join(sec.related)}" if sec.related else "",
        "",
        "| 카드 | 제목 | 요약 | 역할·요소 | 위치 |",
        "|---|---|---|---|---|",
    ]
    for cid in sec.card_ids:
        card = cards_by_id[cid]
        tags = ", ".join(card.role_tags[:3]) if card.role_tags else "-"
        loc = f"p.{card.anchor.page} (L{card.anchor.line_start}-{card.anchor.line_end})" if card.anchor.page else f"L{card.anchor.line_start}-{card.anchor.line_end}"
        lines.append(
            f"| [{cid}](../cards/{cid}.md) | {_cell(card.title)} | {_cell(card.summary[:140])} | "
            f"{_cell(tags)} ({len(card.elements)}) | {loc} |"
        )
    return "\n".join(lines) + "\n"


def _toc_lines(nodes: list[TocNode], depth: int = 0, out: list[str] | None = None, max_heading_level: int = 3) -> list[str]:
    out = out if out is not None else []
    for node in nodes:
        if node.node_type == "heading" and node.level > max_heading_level:
            continue
        pad = "  " * depth
        if node.node_type == "dir":
            out.append(f"{pad}- 📁 {node.title}/")
        elif node.node_type == "doc":
            out.append(f"{pad}- 📄 {node.title} — `{node.source}` → {node.section_id}")
        else:
            out.append(f"{pad}- {node.title} → {node.card_id}")
        _toc_lines(node.children, depth + 1, out, max_heading_level)
    return out


def render_root(manifest: dict[str, Any], build: DeckBuild, quality: dict[str, Any]) -> str:
    stats = manifest.get("stats", {})
    syn = build.synthesis
    lines = [
        "---",
        f"schema: {SCHEMA_VERSION}",
        f"deck: {manifest.get('deckId')}",
        f"title: {manifest.get('title')}",
        f"built: {manifest.get('builtAt')}",
        f"depth: {manifest.get('depth')}",
        "---",
        f"# {manifest.get('title')}",
        "",
        f"원본 {stats.get('files', 0)}개 · 섹션 {stats.get('sections', 0)} · 카드 {stats.get('cards', 0)} · "
        f"표 {stats.get('tables', 0)} · 그림 {stats.get('figures', 0)} · 코드 {stats.get('codeBlocks', 0)} · "
        f"블록 {stats.get('blocks', 0)}",
        "",
    ]
    if syn.overview:
        lines += ["## 이 자료는", syn.overview, ""]
    lines += [
        *packs.data("resource:index/readme.json")["usage"],
        "",
        "## 지도 (섹션)",
        "| 섹션 | 제목 | 페이지 | 카드 | 판단 · 설명 |",
        "|---|---|---|---|---|",
    ]
    for sec in build.sections:
        pg = (
            f"p.{sec.pages[0]}-{sec.pages[1]}" if sec.pages and len(sec.pages) == 2 and sec.pages[0] != sec.pages[1]
            else (f"p.{sec.pages[0]}" if sec.pages else f"`{sec.source}`")
        )
        desc = sec.judgment or sec.description
        lines.append(f"| [{sec.section_id}](sections/{sec.section_id}.md) | {_cell(sec.title)} | {pg} | "
                     f"{len(sec.card_ids)} | {_cell(desc[:140])} |")

    if syn.cross_cutting_axes:
        lines += ["", "## 가로축 (교차 주제)", "| 축 | 설명 | 핵심 카드 | 페이지 |", "|---|---|---|---|"]
        for ax in syn.cross_cutting_axes:
            cids = ", ".join(ax.get("cardIds", [])[:6])
            pgs = ", ".join(f"p.{p}" for p in ax.get("pages", [])[:8]) or "-"
            lines.append(f"| {_cell(ax.get('axis', ''))} | {_cell(ax.get('description', '')[:120])} | {cids} | {pgs} |")

    if syn.defects_and_conflicts:
        lines += ["", "## ⚠️ 결손 · 상충 · 예외 주의"]
        for df in syn.defects_and_conflicts:
            cids = ", ".join(df.get("cardIds", [])[:5])
            suffix = f" ({cids})" if cids else ""
            lines.append(f"- [{df.get('kind', 'note')}] {df.get('note', '')}{suffix}")

    if syn.routing_guide:
        lines += ["", "## 어디로 갈지 (상황별 라우팅)", "| 상황 | 진입 대상 | 활용 힌트 |", "|---|---|---|"]
        for rt in syn.routing_guide:
            tgts = ", ".join(rt.get("targets", [])[:6])
            lines.append(f"| {_cell(rt.get('situation', ''))} | {tgts} | {_cell(rt.get('hint', '')[:120])} |")

    lines += ["", "## 목차 (원문 순서)", *_toc_lines(build.toc), ""]
    if build.assets:
        lines += ["## 자산 목록 (표 · 그림 · 코드)", "| id | 종류 | 캡션 | 상세/시각요약 | 카드 |", "|---|---|---|---|---|"]
        for asset in build.assets:
            if asset.kind == "code" and len(build.assets) > 200:
                continue  # 코드 블록이 아주 많으면 루트에서는 표 · 그림만 보인다 (knowledge.assets 로 전체 조회)
            if asset.kind == "table":
                extra = f"{', '.join(asset.columns[:6])} ({asset.rows}행)"
            elif asset.visual_summary:
                extra = asset.visual_summary
            else:
                extra = asset.target or ", ".join(asset.columns)
            lines.append(f"| {asset.asset_id} | {asset.kind} | {_cell(asset.caption[:80])} | {_cell(extra[:100])} | {asset.card_id} |")
        lines.append("")
    if build.routing:
        lines += ["## 라우팅 표 (키워드 → 카드)"]
        for kw, ids in list(build.routing.items())[:120]:
            lines.append(f"- {kw}: {', '.join(ids)}")
        lines.append("")
    related = [(s.section_id, s.related) for s in build.sections if s.related]
    if related:
        lines += ["## 관련 섹션 연결"]
        for sid, rel in related:
            lines.append(f"- {sid} ↔ {', '.join(rel)}")
        lines.append("")
    gates = quality.get("gates", {})
    if gates:
        lines += ["## 품질", *[f"- {name}: {'통과' if g.get('pass') else '미달'} ({g.get('value')})" for name, g in gates.items()], ""]
    return "\n".join(lines)
