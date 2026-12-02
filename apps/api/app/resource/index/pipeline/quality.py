"""품질 게이트 — 색인이 "제대로" 됐는지 숫자로 판정한다.

게이트가 미달이면 덱은 `ready` 이지만 경고를 단다 (사용자가 범위 · 깊이를 다시 고를 수 있게).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .assemble import DeckBuild
from .contracts import ScopeProfile, SourceDoc
from .ingest import IngestReport


def _gate(value: float, threshold: float, *, higher_is_better: bool = True, fmt: str = "{:.2f}") -> dict[str, Any]:
    ok = value >= threshold if higher_is_better else value <= threshold
    return {"pass": ok, "value": fmt.format(value), "threshold": fmt.format(threshold)}


def _token_set(text: str) -> set[str]:
    return {t.lower() for t in re.findall(r"[A-Za-z0-9]{2,}|[가-힣]{2,}", text)}


def _verify_pdf_bbox_grounding(build: DeckBuild, docs: list[SourceDoc], sample_limit: int = 12) -> tuple[float | None, int, int]:
    """PDF 공간 블록(paragraph/callout/warning/example) 중 최대 12건을 PyMuPDF `clip`으로 역검증한다."""
    pdf_paths = {d.doc_no: Path(d.source_path) for d in docs if d.kind == "pdf" and d.source_path and Path(d.source_path).is_file()}
    if not pdf_paths:
        return None, 0, 0
    candidates = [
        b for b in build.blocks
        if b.doc_no in pdf_paths and b.bbox is not None and b.page is not None
        and b.role in ("paragraph", "callout", "warning", "example")
        and len(_token_set(b.text)) >= 2
    ]
    if not candidates:
        return None, 0, 0

    step = max(1, len(candidates) // sample_limit)
    sampled = candidates[::step][:sample_limit]
    try:
        import pymupdf
    except Exception:
        return None, 0, 0

    by_doc: dict[int, list[Any]] = {}
    for b in sampled:
        by_doc.setdefault(b.doc_no, []).append(b)

    matched = 0
    checked = 0
    for doc_no, blks in by_doc.items():
        try:
            with pymupdf.open(pdf_paths[doc_no]) as pdf:
                for b in blks:
                    pno = int(b.page)
                    if pno < 1 or pno > len(pdf):
                        continue
                    page = pdf[pno - 1]
                    pw, ph = float(page.rect.width or 1.0), float(page.rect.height or 1.0)
                    y0, x0, y1, x1 = b.bbox
                    rect = pymupdf.Rect(
                        max(0.0, (x0 / 1000.0) * pw - 3),
                        max(0.0, (y0 / 1000.0) * ph - 3),
                        min(pw, (x1 / 1000.0) * pw + 3),
                        min(ph, (y1 / 1000.0) * ph + 3),
                    )
                    clip_text = page.get_text("text", clip=rect) or ""
                    blk_toks = _token_set(b.text)
                    clip_toks = _token_set(clip_text)
                    checked += 1
                    if blk_toks and (len(blk_toks & clip_toks) / len(blk_toks)) >= 0.45:
                        matched += 1
        except Exception:
            continue

    if checked == 0:
        return None, 0, 0
    return matched / checked, checked, matched


def evaluate(build: DeckBuild, docs: list[SourceDoc], ingest: IngestReport, profile: ScopeProfile) -> dict[str, Any]:
    cards = build.cards
    n_cards = max(len(cards), 1)

    # 1) 커버리지: 원문 문자 중 조각에 들어간 비율 (빈 줄 제외)
    total_chars = sum(len("".join(ln.strip() for ln in build.doc_lines.get(d.doc_no, []))) for d in docs) or 1
    covered = sum(len("".join(ln.strip() for ln in s.text.split("\n"))) for s in build.segments)
    coverage = min(covered / total_chars, 1.0)

    # 2) 조각 크기가 경계 안에 드는 비율
    sizes = [len(s.text) for s in build.segments]
    in_bounds = sum(1 for n in sizes if n <= profile.max_segment_chars * 1.3) / max(len(sizes), 1)

    # 3) 앵커: 카드의 줄 범위가 원문 안에 있는가
    lines_by_source = {d.rel_path: len(build.doc_lines.get(d.doc_no, [])) for d in docs}
    bad_anchor = sum(
        1 for c in cards
        if c.anchor.line_start < 1 or c.anchor.line_end < c.anchor.line_start or c.anchor.line_end > lines_by_source.get(c.anchor.source, 0)
    )

    # 4) 연결: 끊긴 링크 · 고아 카드(들어오고 나가는 연결이 모두 없는 카드)
    ids = {c.card_id for c in cards}
    broken = sum(1 for c in cards for cid in c.links_out if cid not in ids)
    inbound = {cid for c in cards for cid in c.links_out}
    orphans = sum(1 for c in cards if not c.links_out and c.card_id not in inbound)

    # 5) 요소 밀도 · 근거 확인
    elements = sum(len(c.elements) for c in cards)
    dropped = sum(c.dropped_elements for c in cards)
    enriched = sum(1 for c in cards if c.depth == "enriched")
    grounded_ratio = 1.0 - dropped / max(dropped + sum(1 for c in cards for e in c.elements if e.origin == "llm"), 1)

    # 6) 자산: 표에 캡션 · 열이 있는가, 그림에 설명이 있는가
    tables = [a for a in build.assets if a.kind == "table"]
    figures = [a for a in build.assets if a.kind == "figure"]
    tables_ok = sum(1 for a in tables if a.columns and a.caption) / max(len(tables), 1)
    figures_ok = sum(1 for a in figures if a.caption and a.caption != a.target) / max(len(figures), 1)

    # 7) 표준 계층 AST · 공간 bbox 계측 · PyMuPDF clip 근거 역검증
    pdf_docs = [d for d in docs if d.kind == "pdf"]
    orphan_blocks = sum(int((d.raw_meta.get("stage4") or {}).get("orphanBlocks", 0)) for d in docs)
    declared_counts = [int((d.raw_meta.get("stage1") or {}).get("declaredCount", 0)) for d in pdf_docs]
    declared_matched = [int((d.raw_meta.get("stage1") or {}).get("declaredMatched", 0)) for d in pdf_docs]
    declared_cov = (sum(declared_matched) / sum(declared_counts)) if sum(declared_counts) > 0 else None
    pdf_cards = [c for c in cards if c.anchor.page is not None]
    bbox_cards_ratio = sum(1 for c in pdf_cards if c.anchor.bbox is not None) / max(len(pdf_cards), 1) if pdf_cards else None
    bbox_ground_ratio, bbox_sampled, bbox_matched = _verify_pdf_bbox_grounding(build, docs)
    cross_links_total = sum(len(c.cross_links) for c in cards)

    gates = {
        "coverage": _gate(coverage, 0.97),
        "segmentSize": _gate(in_bounds, 0.95),
        "anchors": _gate(bad_anchor, 0, higher_is_better=False, fmt="{:.0f}"),
        "brokenLinks": _gate(broken, 0, higher_is_better=False, fmt="{:.0f}"),
        "elementDensity": _gate(elements / n_cards, 1.5),
        "orphanBlocks": _gate(orphan_blocks, 0, higher_is_better=False, fmt="{:.0f}"),
    }
    if declared_cov is not None:
        gates["hierarchyCoverage"] = _gate(declared_cov, 0.85)
    if bbox_cards_ratio is not None:
        gates["spatialBbox"] = _gate(bbox_cards_ratio, 0.85)
    if bbox_ground_ratio is not None:
        gates["bboxGrounding"] = _gate(bbox_ground_ratio, 0.70)
    if tables:
        gates["tableLabels"] = _gate(tables_ok, 0.9)
    if figures:
        gates["figureLabels"] = _gate(figures_ok, 0.8)
    if enriched:
        gates["grounding"] = _gate(grounded_ratio, 0.85)
    return {
        "gates": gates,
        "passed": all(g["pass"] for g in gates.values()),
        "metrics": {
            "coverage": round(coverage, 4),
            "segments": len(build.segments),
            "cards": len(cards),
            "enrichedCards": enriched,
            "elements": elements,
            "elementsPerCard": round(elements / n_cards, 2),
            "droppedLlmElements": dropped,
            "orphanCards": orphans,
            "brokenLinks": broken,
            "badAnchors": bad_anchor,
            "tables": len(tables),
            "figures": len(figures),
            "codeBlocks": sum(1 for a in build.assets if a.kind == "code"),
            "hierarchyNodes": len(build.hierarchy),
            "blocks": len(build.blocks),
            "orphanBlocks": orphan_blocks,
            **({"hierarchyCoverage": round(declared_cov, 3)} if declared_cov is not None else {}),
            **({"spatialBboxRatio": round(bbox_cards_ratio, 3)} if bbox_cards_ratio is not None else {}),
            **({"bboxGrounding": round(bbox_ground_ratio, 3), "bboxSampled": bbox_sampled, "bboxMatched": bbox_matched}
               if bbox_ground_ratio is not None else {}),
            "crossCuttingAxes": len(build.synthesis.cross_cutting_axes),
            "crossLinks": cross_links_total,
            "defectsAndConflicts": len(build.synthesis.defects_and_conflicts),
            "segmentChars": {"min": min(sizes) if sizes else 0, "max": max(sizes) if sizes else 0,
                             "mean": round(sum(sizes) / max(len(sizes), 1))},
        },
        "skipped": ingest.skipped,
        "unindexedImages": ingest.images[:200],
    }
