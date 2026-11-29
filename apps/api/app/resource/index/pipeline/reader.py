"""덱 읽기 — `knowledge.*` 도구와 화면이 함께 쓰는 조회 계층.

탐색 비용을 줄이는 핵심은 grep 결과를 **카드 단위로 묶어** 돌려주는 것이다.
grep 이 30줄을 찾아도 모델이 받는 것은 "카드 4장에 몰려 있다 + 각 카드의 제목 · 대표 줄"이고,
모델은 그중 필요한 카드만 연다 (grep → 색인 확인 → 추림).
"""
from __future__ import annotations

import json
import math
import re
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .contracts import Asset, Card, Section
from .extract import tokenize

#: lookup 에서 필드별 가중치 — 제목 · 별칭 · 요소 이름이 본문 요약보다 강한 신호다
_FIELD_WEIGHTS = {"title": 3.0, "path": 1.5, "aliases": 3.0, "keywords": 2.0, "questions": 2.0, "elements": 2.0,
                  "summary": 1.0, "details": 0.7, "assets": 1.5}
#: PDF 원문 아카이브의 쪽 표식 (`<!-- page N -->`)
_PAGE_MARK = re.compile(r"^\s*<!-- page (\d+) -->\s*$")


@dataclass
class _Loaded:
    stamp: float
    manifest: dict[str, Any]
    cards: list[Card]
    by_id: dict[str, Card]
    sections: list[Section]
    sec_by_id: dict[str, Section]
    assets: list[Asset]
    toc: list[dict[str, Any]]
    routing: dict[str, list[str]]
    quality: dict[str, Any]
    #: 카드 id → 조각 본문 줄 (원문 줄 번호 기준)
    texts: dict[str, list[str]]
    index: dict[str, dict[str, Counter]]
    idf: dict[str, float]
    #: kdeck/2 확장 산출물 (kdeck/1 호환: 없으면 빈 값)
    hierarchy: list[dict[str, Any]]
    node_by_id: dict[str, dict[str, Any]]
    page_offsets: dict[str, int]
    blocks: list[dict[str, Any]]
    synthesis: dict[str, Any]


def _stem(tok: str) -> str:
    if re.fullmatch(r"[a-z][a-z0-9\-]+", tok) and len(tok) > 4:
        for suf in ("ing", "es", "s", "ed"):
            if tok.endswith(suf) and len(tok) - len(suf) >= 3:
                return tok[: -len(suf)]
    return tok


def _toks(text: str) -> list[str]:
    return [_stem(t) for t in tokenize(text)]


class DeckReader:
    """덱 폴더 하나를 읽는다. `deck.json` 이 바뀌면(재색인) 다시 읽는다."""

    def __init__(self, deck_dir: Path) -> None:
        self.deck_dir = deck_dir
        self._lock = threading.Lock()
        self._loaded: Optional[_Loaded] = None

    @property
    def exists(self) -> bool:
        return (self.deck_dir / "deck.json").exists()

    def _load(self) -> _Loaded:
        stamp = (self.deck_dir / "deck.json").stat().st_mtime
        with self._lock:
            if self._loaded and self._loaded.stamp == stamp:
                return self._loaded
            read = lambda name: json.loads((self.deck_dir / name).read_text(encoding="utf-8"))  # noqa: E731
            cards = [Card.from_dict(c) for c in read("cards.json")]
            sections = [Section.from_dict(s) for s in read("sections.json")]
            assets = [Asset.from_dict(a) for a in read("assets.json")]
            texts: dict[str, list[str]] = {}
            for card in cards:
                path = self.deck_dir / card.archive_path
                try:
                    body = path.read_text(encoding="utf-8").split("\n")
                except OSError:
                    body = []
                # 프론트매터 7줄 다음이 본문
                texts[card.card_id] = body[7:] if len(body) > 7 else []
            assets_by_card: dict[str, list[Asset]] = defaultdict(list)
            for a in assets:
                assets_by_card[a.card_id].append(a)
            index: dict[str, dict[str, Counter]] = {}
            df: Counter = Counter()
            for card in cards:
                fields = {
                    "title": Counter(_toks(card.title)),
                    "path": Counter(_toks(" ".join(card.heading_path))),
                    "aliases": Counter(_toks(" ".join(card.aliases))),
                    "keywords": Counter(_toks(" ".join(card.keywords))),
                    "questions": Counter(_toks(" ".join(card.questions))),
                    "elements": Counter(_toks(" ".join(e.name for e in card.elements))),
                    "summary": Counter(_toks(card.summary)),
                    "details": Counter(_toks(" ".join(e.detail for e in card.elements))),
                    "assets": Counter(_toks(" ".join(f"{a.caption} {' '.join(a.columns)} {' '.join(a.row_keys)}"
                                                     for a in assets_by_card.get(card.card_id, [])))),
                }
                index[card.card_id] = fields
                seen: set[str] = set()
                for counter in fields.values():
                    seen.update(counter.keys())
                df.update(seen)
            n = max(len(cards), 1)
            idf = {tok: math.log(1 + (n - d + 0.5) / (d + 0.5)) for tok, d in df.items()}

            def read_opt(name: str, default: Any) -> Any:
                p = self.deck_dir / name
                if not p.is_file():
                    return default
                try:
                    return json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    return default

            hraw = read_opt("hierarchy.json", {})
            hnodes = hraw.get("nodes") if isinstance(hraw, dict) else []
            if not isinstance(hnodes, list):
                hnodes = []
            page_offsets = hraw.get("pageOffsets") if isinstance(hraw, dict) and isinstance(hraw.get("pageOffsets"), dict) else {}
            blocks = read_opt("blocks.json", [])
            if not isinstance(blocks, list):
                blocks = []
            synthesis = read_opt("synthesis.json", {})
            if not isinstance(synthesis, dict):
                synthesis = {}

            self._loaded = _Loaded(
                stamp=stamp,
                manifest=read("deck.json"),
                cards=cards,
                by_id={c.card_id: c for c in cards},
                sections=sections,
                sec_by_id={s.section_id: s for s in sections},
                assets=assets,
                toc=read("toc.json"),
                routing=read("routing.json"),
                quality=read("quality.json"),
                texts=texts,
                index=index,
                idf=idf,
                hierarchy=hnodes,
                node_by_id={str(nd.get("nodeId") or ""): nd for nd in hnodes if isinstance(nd, dict) and nd.get("nodeId")},
                page_offsets=page_offsets,
                blocks=blocks,
                synthesis=synthesis,
            )
            return self._loaded

    # --- 지도 ------------------------------------------------------------------

    def manifest(self) -> dict[str, Any]:
        return self._load().manifest

    def quality(self) -> dict[str, Any]:
        return self._load().quality

    def brief(self, max_chars: int = 7000) -> str:
        """Composer 첨부에 들어가는 지도 요약 — 첫 턴에 도구 없이 범위를 잡게 한다."""
        d = self._load()
        st = d.manifest.get("stats", {})
        lines = [
            f"덱: {d.manifest.get('title')} (deckId={d.manifest.get('deckId')}, depth={d.manifest.get('depth')}, schema={d.manifest.get('schema', 'kdeck/1')})",
            f"원본 {st.get('files')} · 섹션 {st.get('sections')} · 카드 {st.get('cards')} · 표 {st.get('tables')} · 그림 {st.get('figures')} · 코드 {st.get('codeBlocks')}",
        ]
        ov = str(d.synthesis.get("overview") or "").strip()
        if ov:
            lines.append(f"개요: {ov[:320]}")
        axes = d.synthesis.get("crossCuttingAxes") or []
        if axes:
            lines.append("가로축: " + " | ".join(str(a.get("axis") or "") for a in axes[:5] if isinstance(a, dict)))
        defects = d.synthesis.get("defectsAndConflicts") or []
        if defects:
            lines.append("⚠️ 주의·결손: " + " ; ".join(str(x.get("note") or "")[:100] for x in defects[:2] if isinstance(x, dict)))
        lines.append("섹션 지도 (id | 제목 | 원본/쪽 | 카드 수 | 키워드):")
        for sec in d.sections:
            pg = (
                f"p.{sec.pages[0]}-{sec.pages[1]}" if sec.pages and len(sec.pages) == 2 and sec.pages[0] != sec.pages[1]
                else (f"p.{sec.pages[0]}" if sec.pages else sec.source)
            )
            lines.append(f"{sec.section_id} | {sec.title} | {pg} | {len(sec.card_ids)} | {', '.join(sec.keywords[:5])}")
        text = "\n".join(lines)
        if len(text) > max_chars:
            text = text[:max_chars] + "\n…(섹션이 더 있다 — knowledge.toc / knowledge.synthesis 로 전체 구조를 본다)"
        return text

    def synthesis(self) -> dict[str, Any]:
        """문서 전체 종합(`# 이 자료는`, `# 가로축`, `# ⚠️ 결손·상충`, `# 어디로 갈지`, L1 골격)."""
        d = self._load()
        l1_outline = [
            {
                "nodeId": nd.get("nodeId"),
                "title": nd.get("title"),
                "pages": nd.get("pages"),
                "origin": nd.get("origin"),
                "childrenCount": len(nd.get("childrenIds") or []),
            }
            for nd in d.hierarchy
            if nd.get("level") == 1
        ]
        return {
            "schema": d.manifest.get("schema", "kdeck/1"),
            "overview": d.synthesis.get("overview") or "",
            "crossCuttingAxes": d.synthesis.get("crossCuttingAxes") or [],
            "defectsAndConflicts": d.synthesis.get("defectsAndConflicts") or [],
            "routingGuide": d.synthesis.get("routingGuide") or [],
            "pageOffsets": d.page_offsets,
            "l1Outline": l1_outline,
            "sections": len(d.sections),
            "cards": len(d.cards),
            "blocks": len(d.blocks),
        }

    def _node_path(self, d: _Loaded, node_id: str) -> list[str]:
        out: list[str] = []
        cur = d.node_by_id.get(node_id)
        guard = 0
        while cur and cur.get("level", 0) > 0 and guard < 12:
            out.append(str(cur.get("title") or ""))
            cur = d.node_by_id.get(str(cur.get("parentId") or ""))
            guard += 1
        out.reverse()
        return out

    @staticmethod
    def _bbox_overlap_score(a: list[int], b: list[int]) -> float:
        """두 [y0, x0, y1, x1] 박스 간의 IoU + 포함률 조합 점수(0..1)."""
        iy0, ix0 = max(a[0], b[0]), max(a[1], b[1])
        iy1, ix1 = min(a[2], b[2]), min(a[3], b[3])
        if iy1 <= iy0 or ix1 <= ix0:
            return 0.0
        inter = float((iy1 - iy0) * (ix1 - ix0))
        area_a = max(1.0, float((a[2] - a[0]) * (a[3] - a[1])))
        area_b = max(1.0, float((b[2] - b[0]) * (b[3] - b[1])))
        iou = inter / max(1.0, area_a + area_b - inter)
        contain = inter / min(area_a, area_b)
        return round(0.5 * iou + 0.5 * contain, 4)

    def locate(self, page: int, bbox: Optional[list[float]] = None, *, source: str = "") -> dict[str, Any]:
        """사용자가 포인팅한 (page, bbox) 좌표를 표준 계층 노드 · L5 블록 · 카드 · 그림 · 가로축으로 역매핑한다."""
        d = self._load()
        qbox = [int(round(x)) for x in bbox[:4]] if isinstance(bbox, (list, tuple)) and len(bbox) >= 4 else None
        src_filter = source.strip().lower()

        page_blocks: list[tuple[float, dict[str, Any]]] = []
        for b in d.blocks:
            if b.get("page") != page:
                continue
            card = d.by_id.get(str(b.get("cardId") or ""))
            if src_filter and card and src_filter not in card.anchor.source.lower():
                continue
            bb = b.get("bbox")
            if qbox is not None and isinstance(bb, list) and len(bb) >= 4:
                score = self._bbox_overlap_score(qbox, [int(x) for x in bb[:4]])
                # 겹침이 조금이라도 있거나, 같은 페이지의 콜아웃/유의사항/그림은 보조 문맥으로 유지
                if score > 0:
                    page_blocks.append((score, b))
            else:
                page_blocks.append((1.0, b))

        # qbox 가 있는데 겹친 블록이 0건이면 해당 페이지 전체 블록을 거리순으로 반환(절대 빈손 반환 방지)
        fallback_used = False
        if qbox is not None and not page_blocks:
            fallback_used = True
            qcy = (qbox[0] + qbox[2]) / 2.0
            qcx = (qbox[1] + qbox[3]) / 2.0
            for b in d.blocks:
                if b.get("page") != page:
                    continue
                bb = b.get("bbox")
                if isinstance(bb, list) and len(bb) >= 4:
                    dist = math.hypot(((bb[0] + bb[2]) / 2.0) - qcy, ((bb[1] + bb[3]) / 2.0) - qcx)
                    page_blocks.append((round(1.0 / (1.0 + dist / 100.0), 4), b))
                else:
                    page_blocks.append((0.1, b))

        if qbox is not None:
            page_blocks.sort(key=lambda x: (-x[0], (x[1].get("bbox") or [0])[0]))
        else:
            page_blocks.sort(key=lambda x: ((x[1].get("bbox") or [0, 0])[0], (x[1].get("bbox") or [0, 0])[1]))

        matched_blocks = []
        card_ids_ordered: list[str] = []
        node_ids_ordered: list[str] = []
        for score, b in page_blocks[:24]:
            cid = str(b.get("cardId") or "")
            nid = str(b.get("nodeId") or "")
            if cid and cid not in card_ids_ordered:
                card_ids_ordered.append(cid)
            if nid and nid not in node_ids_ordered:
                node_ids_ordered.append(nid)
            matched_blocks.append({
                "blockId": b.get("blockId"),
                "role": b.get("role"),
                "subrole": b.get("subrole") or "",
                "score": score,
                "page": b.get("page"),
                "printedPage": b.get("printedPage"),
                "bbox": b.get("bbox"),
                "text": str(b.get("text") or "")[:360],
                "nodeId": nid,
                "cardId": cid,
            })

        # 블록이 없는 경우라도 카드의 anchor.page / regions 로 매칭
        if not card_ids_ordered:
            for c in d.cards:
                if c.anchor.page == page or any(r.get("page") == page for r in c.anchor.regions):
                    if not src_filter or src_filter in c.anchor.source.lower():
                        card_ids_ordered.append(c.card_id)

        cards_out = self.cards(card_ids_ordered[:4])
        # 해당 페이지 자산(표·그림 + cropPath + visualSummary)
        assets_out = []
        for a in d.assets:
            if a.anchor.page == page and (not src_filter or src_filter in a.anchor.source.lower()):
                ov = self._bbox_overlap_score(qbox, a.bbox) if (qbox and a.bbox) else 1.0
                assets_out.append({
                    "id": a.asset_id,
                    "kind": a.kind,
                    "caption": a.caption,
                    "bbox": a.bbox,
                    "overlap": ov,
                    "cropPath": a.crop_path,
                    "visualSummary": a.visual_summary,
                    "columns": a.columns[:8],
                    "rows": a.rows,
                    "cardId": a.card_id,
                    "source": a.anchor.source,
                })

        # 계층 경로 & 관련 가로축
        primary_node_id = node_ids_ordered[0] if node_ids_ordered else (d.by_id[card_ids_ordered[0]].node_id if card_ids_ordered and card_ids_ordered[0] in d.by_id else "")
        hierarchy_path = self._node_path(d, primary_node_id) if primary_node_id else (d.by_id[card_ids_ordered[0]].heading_path if card_ids_ordered and card_ids_ordered[0] in d.by_id else [])
        card_set = set(card_ids_ordered)
        related_axes = [
            {
                "axis": ax.get("axis"),
                "description": ax.get("description"),
                "pages": ax.get("pages", [])[:10],
                "cardIds": ax.get("cardIds", [])[:8],
            }
            for ax in (d.synthesis.get("crossCuttingAxes") or [])
            if isinstance(ax, dict) and (set(ax.get("cardIds") or []) & card_set or page in (ax.get("pages") or []))
        ]
        source_file = d.by_id[card_ids_ordered[0]].anchor.source if card_ids_ordered and card_ids_ordered[0] in d.by_id else ""
        return {
            "page": page,
            "queryBbox": qbox,
            "fallbackToPage": fallback_used,
            "source": source_file,
            "nodeId": primary_node_id,
            "hierarchyPath": hierarchy_path,
            "blocks": matched_blocks,
            "cards": cards_out,
            "assets": assets_out[:12],
            "relatedAxes": related_axes[:6],
        }

    def filter_blocks(
        self,
        *,
        node_ids: Optional[list[str]] = None,
        section_ids: Optional[list[str]] = None,
        roles: Optional[list[str]] = None,
        query: str = "",
        limit: int = 60,
    ) -> dict[str, Any]:
        """지정한 계층 노드/섹션 범위에서 특정 L5 역할(callout:KEYPOINT · warning · table · figure · chapter_cover 등)의 블록과 정확 bbox 를 추출한다."""
        d = self._load()

        # node_ids 가 주어지면 모든 자손 계층 노드까지 자동 확장한다 (예: Chapter 노드 하나로 하위 절 전부 포함!)
        allowed_nodes: Optional[set[str]] = None
        if node_ids:
            allowed_nodes = set()
            queue = [str(n).strip() for n in node_ids if str(n).strip()]
            while queue:
                cur = queue.pop(0)
                if cur in allowed_nodes:
                    continue
                allowed_nodes.add(cur)
                nd = d.node_by_id.get(cur)
                if nd:
                    for ch in nd.get("childrenIds") or []:
                        if ch not in allowed_nodes:
                            queue.append(str(ch))

        allowed_sections = {str(s).strip() for s in (section_ids or []) if str(s).strip()} or None
        wanted_roles = [str(r).strip().lower() for r in (roles or []) if str(r).strip()]
        want_chapter_cover = "chapter_cover" in wanted_roles
        block_roles = [r for r in wanted_roles if r != "chapter_cover"]
        q_toks = set(_toks(query)) if query.strip() else set()

        def role_matches(b: dict[str, Any]) -> bool:
            if not block_roles:
                return not want_chapter_cover
            role = str(b.get("role") or "").lower()
            sub = str(b.get("subrole") or "").lower()
            full = f"{role}:{sub}" if sub else role
            for wr in block_roles:
                if wr == role or wr == full or (":" in wr and full == wr) or (sub and wr == sub):
                    return True
            return False

        results: list[dict[str, Any]] = []

        # 1) `chapter_cover` 가 요청되면 선택된 상위 계층 노드의 첫 페이지 앵커를 표지 마크 후보로 먼저 추가
        if want_chapter_cover:
            cover_nodes = (
                [d.node_by_id[nid] for nid in (node_ids or []) if nid in d.node_by_id]
                if node_ids
                else [nd for nd in d.hierarchy if nd.get("level") in (1, 2)]
            )
            for nd in cover_nodes:
                pages = nd.get("pages")
                p_start = int(pages[0]) if isinstance(pages, list) and pages else None
                if p_start is None:
                    continue
                # 해당 첫 페이지 최상단 블록의 bbox 를 대표 좌표로 사용 (없으면 상단 배너 영역)
                top_blk = next(
                    (b for b in d.blocks if b.get("page") == p_start and b.get("bbox")),
                    None,
                )
                results.append({
                    "blockId": f"COVER-{nd.get('nodeId')}",
                    "role": "chapter_cover",
                    "subrole": f"L{nd.get('level')}",
                    "page": p_start,
                    "printedPage": nd.get("printedPage"),
                    "bbox": (top_blk.get("bbox") if top_blk else [80, 80, 220, 900]),
                    "text": str(nd.get("title") or ""),
                    "nodeId": nd.get("nodeId"),
                    "nodePath": self._node_path(d, str(nd.get("nodeId") or "")),
                    "cardId": (nd.get("cardIds") or [""])[0],
                    "sectionId": d.by_id[(nd.get("cardIds") or [""])[0]].section_id if (nd.get("cardIds") and nd["cardIds"][0] in d.by_id) else "",
                    "source": str(nd.get("source") or ""),
                })

        # 2) L5 DocBlock 필터링
        for b in d.blocks:
            nid = str(b.get("nodeId") or "")
            cid = str(b.get("cardId") or "")
            card = d.by_id.get(cid)
            sid = card.section_id if card else ""
            if allowed_nodes is not None and nid not in allowed_nodes:
                continue
            if allowed_sections is not None and sid not in allowed_sections:
                continue
            if not role_matches(b):
                continue
            txt = str(b.get("text") or "")
            if q_toks and not (q_toks & set(_toks(txt))):
                continue
            results.append({
                "blockId": b.get("blockId"),
                "role": b.get("role"),
                "subrole": b.get("subrole") or "",
                "page": b.get("page"),
                "printedPage": b.get("printedPage"),
                "bbox": b.get("bbox"),
                "text": txt[:320],
                "nodeId": nid,
                "nodePath": self._node_path(d, nid),
                "cardId": cid,
                "sectionId": sid,
                "source": card.anchor.source if card else "",
            })

        # 페이지 · 세로 위치 순 정렬
        results.sort(key=lambda r: (r.get("page") or 0, (r.get("bbox") or [0])[0]))
        total = len(results)
        return {
            "total": total,
            "truncated": total > limit,
            "blocks": results[:limit],
        }

    def toc(self, section_id: Optional[str] = None, max_level: int = 3, max_lines: int = 500) -> dict[str, Any]:
        d = self._load()
        out: list[str] = []

        def walk(nodes: list[dict[str, Any]], depth: int) -> None:
            for node in nodes:
                if len(out) >= max_lines:
                    return
                if section_id and node.get("type") != "dir" and node.get("sectionId") and node.get("sectionId") != section_id \
                        and node.get("type") == "doc":
                    continue
                if node.get("type") == "heading" and node.get("level", 1) > max_level:
                    continue
                pad = "  " * depth
                kind = node.get("type")
                if kind == "dir":
                    out.append(f"{pad}{node['title']}/")
                elif kind == "doc":
                    out.append(f"{pad}[{node.get('sectionId')}] {node['title']} ({node.get('source')})")
                else:
                    out.append(f"{pad}- {node['title']} → {node.get('cardId', '')}")
                walk(node.get("children") or [], depth + 1)

        walk(d.toc, 0)
        hierarchy_outline = [
            {
                "nodeId": nd.get("nodeId"),
                "level": nd.get("level"),
                "parentId": nd.get("parentId"),
                "title": nd.get("title"),
                "pages": nd.get("pages"),
                "origin": nd.get("origin"),
                "blockCounts": nd.get("blockCounts") or {},
            }
            for nd in d.hierarchy
            if 1 <= int(nd.get("level") or 0) <= max_level
        ][:200]
        return {
            "toc": "\n".join(out),
            "truncated": len(out) >= max_lines,
            "sections": len(d.sections),
            "cards": len(d.cards),
            **({"hierarchy": hierarchy_outline, "pageOffsets": d.page_offsets} if hierarchy_outline else {}),
        }

    def section(self, section_id: str) -> dict[str, Any]:
        d = self._load()
        sec = d.sec_by_id.get(section_id)
        if not sec:
            raise KeyError(f"없는 섹션: {section_id}")
        return {
            "sectionId": sec.section_id,
            "title": sec.title,
            "source": sec.source,
            "keywords": sec.keywords,
            "related": [{"sectionId": r, "title": d.sec_by_id[r].title} for r in sec.related if r in d.sec_by_id],
            "cards": [
                {"cardId": cid, "title": d.by_id[cid].title, "summary": d.by_id[cid].summary[:180],
                 "lines": f"{d.by_id[cid].anchor.line_start}-{d.by_id[cid].anchor.line_end}",
                 "assets": d.by_id[cid].asset_ids[:6]}
                for cid in sec.card_ids
            ],
        }

    def cards(self, card_ids: list[str], *, max_elements: int = 24) -> list[dict[str, Any]]:
        d = self._load()
        out: list[dict[str, Any]] = []
        assets = {a.asset_id: a for a in d.assets}
        for cid in card_ids[:6]:
            card = d.by_id.get(cid)
            if not card:
                out.append({"cardId": cid, "error": "없는 카드"})
                continue
            out.append({
                "cardId": card.card_id,
                "section": f"{card.section_id} {d.sec_by_id[card.section_id].title}",
                "title": card.title,
                "path": " > ".join(card.heading_path),
                "summary": card.summary,
                "elements": [e.to_dict() for e in card.elements[:max_elements]],
                "assets": [
                    {
                        "id": a.asset_id,
                        "kind": a.kind,
                        "caption": a.caption,
                        "columns": a.columns,
                        "rows": a.rows,
                        **({"bbox": a.bbox} if a.bbox else {}),
                        **({"cropPath": a.crop_path} if a.crop_path else {}),
                        **({"visualSummary": a.visual_summary} if a.visual_summary else {}),
                    }
                    for a in (assets[x] for x in card.asset_ids if x in assets) if a.kind != "code"
                ][:8],
                "linksOut": [{"cardId": x, "title": d.by_id[x].title} for x in card.links_out if x in d.by_id],
                **({"crossLinks": [cl.to_dict() for cl in card.cross_links]} if card.cross_links else {}),
                **({"roleTags": card.role_tags} if card.role_tags else {}),
                **({"nodeId": card.node_id} if card.node_id else {}),
                "source": card.anchor.label(),
                **({"page": card.anchor.page} if card.anchor.page else {}),
                **({"bbox": card.anchor.bbox} if card.anchor.bbox else {}),
            })
        return out

    def assets(self, kind: Optional[str] = None, query: str = "", limit: int = 30) -> dict[str, Any]:
        d = self._load()
        items = [a for a in d.assets if not kind or a.kind == kind]
        q = set(_toks(query))
        if q:
            scored = []
            for a in items:
                hay = set(_toks(f"{a.caption} {a.summary} {a.visual_summary} {' '.join(a.columns)} {' '.join(a.row_keys)} {d.by_id[a.card_id].title}"))
                hit = len(q & hay)
                if hit:
                    scored.append((hit, a))
            items = [a for _, a in sorted(scored, key=lambda x: -x[0])]
        return {
            "total": len(items),
            "assets": [
                {
                    "id": a.asset_id,
                    "kind": a.kind,
                    "caption": a.caption,
                    "summary": a.summary[:160],
                    "columns": a.columns,
                    "rows": a.rows,
                    "rowKeys": a.row_keys[:12],
                    "target": a.target,
                    "cardId": a.card_id,
                    "source": a.anchor.label(),
                    **({"page": a.anchor.page} if a.anchor.page else {}),
                    **({"bbox": a.bbox} if a.bbox else {}),
                    **({"cropPath": a.crop_path} if a.crop_path else {}),
                    **({"visualSummary": a.visual_summary} if a.visual_summary else {}),
                }
                for a in items[:limit]
            ],
        }

    # --- 찾기 ------------------------------------------------------------------

    def lookup(self, query: str, limit: int = 8) -> dict[str, Any]:
        """대충 물어도 맞는 카드를 고른다 — 제목 · 별칭 · 요소 · 예상 질문 · 표의 행 이름까지 본다."""
        d = self._load()
        q = _toks(query)
        raw_terms = [t.lower() for t in re.findall(r"--[\w-]+|/[\w-]+|`([^`]+)`", query) if t]
        scores: list[tuple[float, str, list[str]]] = []
        for cid, fields in d.index.items():
            total = 0.0
            why: list[str] = []
            for fname, counter in fields.items():
                part = 0.0
                for tok in q:
                    tf = counter.get(tok, 0)
                    if not tf and len(tok) >= 4:
                        # 한국어 합성어 · 접두 일치 (`샌드박스모드` ↔ `샌드박스`)
                        tf = sum(v for k, v in counter.items() if len(k) >= 3 and (k.startswith(tok) or tok.startswith(k)))
                        tf = min(tf, 2) * 0.5
                    if tf:
                        part += d.idf.get(tok, 1.0) * tf / (tf + 1.0)
                if part:
                    total += _FIELD_WEIGHTS[fname] * part
                    why.append(fname)
            card = d.by_id[cid]
            for term in raw_terms:
                if any(term == e.name.lower() for e in card.elements) or term in card.title.lower():
                    total += 6.0
                    why.append("exact")
            if total > 0:
                scores.append((total, cid, why))
        scores.sort(key=lambda x: -x[0])
        top = scores[:limit]
        by_section = Counter(d.by_id[cid].section_id for _, cid, _ in scores[:30])
        return {
            "query": query,
            "candidates": [
                {"cardId": cid, "score": round(s, 2), "title": d.by_id[cid].title,
                 "section": d.by_id[cid].section_id, "summary": d.by_id[cid].summary[:160], "matched": sorted(set(why)),
                 **({"page": d.by_id[cid].anchor.page} if d.by_id[cid].anchor.page else {})}
                for s, cid, why in top
            ],
            "sections": [{"sectionId": sid, "title": d.sec_by_id[sid].title, "candidates": n} for sid, n in by_section.most_common(5)],
        }

    def grep(self, pattern: str, *, regex: bool = False, section_id: Optional[str] = None,
             max_cards: int = 10, lines_per_card: int = 3) -> dict[str, Any]:
        d = self._load()
        try:
            rx = re.compile(pattern if regex else re.escape(pattern), re.I)
        except re.error as exc:
            raise ValueError(f"정규식 오류: {exc}") from exc
        per_card: dict[str, list[tuple[int, str]]] = defaultdict(list)
        total = 0
        for card in d.cards:
            if section_id and card.section_id != section_id:
                continue
            page = card.anchor.page
            for off, line in enumerate(d.texts.get(card.card_id, [])):
                marker = _PAGE_MARK.match(line)
                if marker:  # PDF 원문은 쪽마다 `<!-- page N -->` 표식이 있다 — 맞은 줄의 실제 쪽을 따라간다
                    page = int(marker.group(1))
                    continue
                if rx.search(line):
                    total += 1
                    per_card[card.card_id].append((card.anchor.line_start + off, line.strip(), page))
        title_hit = {cid for cid in per_card if rx.search(d.by_id[cid].title)}
        ranked = sorted(per_card.items(), key=lambda kv: (kv[0] not in title_hit, -len(kv[1]), kv[0]))
        sections = Counter(d.by_id[cid].section_id for cid in per_card)
        return {
            "pattern": pattern,
            "totalHits": total,
            "cardsHit": len(per_card),
            "sections": [{"sectionId": sid, "title": d.sec_by_id[sid].title, "cards": n} for sid, n in sections.most_common(8)],
            "results": [
                {"cardId": cid, "title": d.by_id[cid].title, "section": d.by_id[cid].section_id, "hits": len(hits),
                 "lines": [{"line": ln, "text": text[:220], **({"page": pg} if pg else {})} for ln, text, pg in hits[:lines_per_card]],
                 "source": d.by_id[cid].anchor.source}
                for cid, hits in ranked[:max_cards]
            ],
            "truncated": len(ranked) > max_cards,
        }

    def source(self, card_id: str, *, line_from: Optional[int] = None, line_to: Optional[int] = None,
               max_chars: int = 6000) -> dict[str, Any]:
        d = self._load()
        card = d.by_id.get(card_id)
        if not card:
            raise KeyError(f"없는 카드: {card_id}")
        body = d.texts.get(card_id, [])
        start = card.anchor.line_start
        lo = max(line_from or start, start)
        hi = min(line_to or card.anchor.line_end, card.anchor.line_end)
        out: list[str] = []
        size = 0
        for off, line in enumerate(body):
            ln = start + off
            if ln < lo or ln > hi:
                continue
            row = f"L{ln}: {line}"
            if size + len(row) > max_chars:
                out.append("…(잘림 — lineFrom/lineTo 로 나머지를 읽는다)")
                break
            out.append(row)
            size += len(row) + 1
        return {"cardId": card_id, "source": card.anchor.source, "lines": f"{lo}-{hi}", "text": "\n".join(out)}

    def card_titles(self) -> dict[str, str]:
        d = self._load()
        return {c.card_id: c.title for c in d.cards}

    def sections_overview(self) -> list[dict[str, Any]]:
        d = self._load()
        return [{"sectionId": s.section_id, "title": s.title, "source": s.source, "cardIds": s.card_ids,
                 "keywords": s.keywords[:6], "description": s.description} for s in d.sections]

    def full_document(self, card_id: str) -> dict[str, Any]:
        """카드가 속한 원본 문서 전체를 아카이브 세그먼트들로부터 복원한다."""
        d = self._load()
        card = d.by_id.get(card_id)
        if not card or not card.archive_path:
            return {}
        card_file = self.deck_dir / card.archive_path
        section_dir = card_file.parent
        if not section_dir.exists() or not section_dir.is_dir():
            return {}
        md_files = sorted([p for p in section_dir.iterdir() if p.is_file() and p.suffix.lower() == ".md"])
        total_lines: list[str] = []
        for p in md_files:
            try:
                raw_lines = p.read_text(encoding="utf-8").split("\n")
                # 프론트매터 7줄 다음이 본문
                body = raw_lines[7:] if len(raw_lines) > 7 else raw_lines
                total_lines.extend(body)
            except OSError:
                continue
        return {
            "source": card.anchor.source,
            "totalLines": len(total_lines),
            "lines": [f"L{idx + 1}: {line}" for idx, line in enumerate(total_lines)],
            "highlight": [card.anchor.line_start, card.anchor.line_end],
        }

    def card_detail(self, card_id: str) -> dict[str, Any]:
        """화면의 카드 미리보기 — 카드 전체 + 원문 조각 및 전체 원본 문서 복원."""
        found = self.cards([card_id], max_elements=48)
        detail = found[0] if found else {"cardId": card_id, "error": "없는 카드"}
        if "error" not in detail:
            d = self._load()
            card = d.by_id[card_id]
            detail["keywords"] = card.keywords
            detail["aliases"] = card.aliases
            detail["questions"] = card.questions
            detail["depth"] = card.depth
            detail["sourceText"] = self.source(card_id, max_chars=12000)["text"]
            full_doc = self.full_document(card_id)
            if full_doc and full_doc.get("lines"):
                detail["fullDocument"] = "\n".join(full_doc["lines"])
                detail["highlightRange"] = full_doc["highlight"]
                detail["totalDocumentLines"] = full_doc["totalLines"]

            # 원문이 PDF 인 경우의 서빙 URL 및 하이라이트 페이지/박스 연동
            source_name = getattr(card.anchor, "source", "") or ""
            anchor_page = getattr(card.anchor, "page", None)
            is_pdf = source_name.lower().endswith(".pdf") or anchor_page is not None
            if is_pdf:
                detail["isPdf"] = True
                detail["pdfPage"] = anchor_page or 1
                detail["pdfBox"] = getattr(card.anchor, "box", None)
                # 원본 PDF 파일 탐색
                pdf_file = None
                candidates = [
                    self.deck_dir / "sources" / source_name,
                    self.deck_dir / source_name,
                ]
                for c in candidates:
                    if c.exists() and c.is_file():
                        pdf_file = c
                        break
                if not pdf_file:
                    for sp in d.manifest.get("sourcePaths", []):
                        p = Path(sp)
                        if p.name == source_name or (p.is_file() and p.suffix.lower() == ".pdf"):
                            if p.exists():
                                pdf_file = p
                                break
                if pdf_file and pdf_file.exists():
                    detail["pdfUrl"] = f"/api/resources/raw-file?path={pdf_file.resolve().as_posix()}"

            # 같은 원본 문서(source)를 공유하는 동일 문서 내 카드들의 하이라이트 구간들
            siblings = []
            for other_card in d.cards:
                if other_card.anchor.source == card.anchor.source:
                    siblings.append({
                        "cardId": other_card.card_id,
                        "title": other_card.title,
                        "lines": [other_card.anchor.line_start, other_card.anchor.line_end],
                        "page": other_card.anchor.page,
                        "box": getattr(other_card.anchor, "box", None),
                        "isCurrent": other_card.card_id == card_id,
                    })
            detail["siblings"] = siblings
        return detail

    def scoped(self, sections: Optional[set[str]]) -> "DeckReader":
        """고른 섹션만 보이는 읽기 창 (RM 섹션 체크박스). 비면 덱 전체."""
        if not sections:
            return self
        return _ScopedReader(self, frozenset(sections))


class _ScopedReader(DeckReader):
    """원래 덱을 그대로 두고, 고른 섹션의 카드 · 자산 · 원문 · 목차만 보이게 거른다.

    모든 조회가 `_load()` 를 거치므로 여기서 한 번 걸러 두면 toc · lookup · grep · cards · source · brief 가 같이 좁혀진다.
    고르지 않은 섹션의 카드는 "없는 카드" 로 보인다.
    """

    def __init__(self, base: DeckReader, sections: frozenset[str]) -> None:
        super().__init__(base.deck_dir)
        self._base = base
        self._sections = sections
        self._view: Optional[_Loaded] = None

    @property
    def exists(self) -> bool:
        return self._base.exists

    def _load(self) -> _Loaded:
        full = self._base._load()
        with self._lock:
            if self._view is not None and self._view.stamp == full.stamp:
                return self._view
            keep = self._sections
            cards = [c for c in full.cards if c.section_id in keep]
            ids = {c.card_id for c in cards}
            sections = [s for s in full.sections if s.section_id in keep]
            assets = [a for a in full.assets if a.card_id in ids]
            manifest = dict(full.manifest)
            stats = dict(manifest.get("stats") or {})
            stats.update({"sections": len(sections), "cards": len(cards),
                          "tables": sum(1 for a in assets if a.kind == "table"),
                          "figures": sum(1 for a in assets if a.kind == "figure"),
                          "codeBlocks": sum(1 for a in assets if a.kind == "code")})
            manifest["stats"] = stats
            manifest["scopedSections"] = sorted(keep)
            scoped_blocks = [b for b in full.blocks if str(b.get("cardId") or "") in ids]
            self._view = _Loaded(
                stamp=full.stamp,
                manifest=manifest,
                cards=cards,
                by_id={c.card_id: c for c in cards},
                sections=sections,
                sec_by_id={s.section_id: s for s in sections},
                assets=assets,
                toc=_prune_toc(full.toc, keep),
                routing={k: [x for x in v if x in ids] for k, v in full.routing.items() if any(x in ids for x in v)},
                quality=full.quality,
                texts={k: v for k, v in full.texts.items() if k in ids},
                index={k: v for k, v in full.index.items() if k in ids},
                idf=full.idf,
                hierarchy=full.hierarchy,
                node_by_id=full.node_by_id,
                page_offsets=full.page_offsets,
                blocks=scoped_blocks,
                synthesis=full.synthesis,
            )
            return self._view


def _prune_toc(nodes: list[dict[str, Any]], keep: frozenset[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for node in nodes:
        sid = node.get("sectionId")
        if node.get("type") == "doc" and sid and sid not in keep:
            continue
        children = _prune_toc(node.get("children") or [], keep)
        if node.get("type") == "dir" and not children:
            continue
        out.append({**node, "children": children} if node.get("children") is not None else node)
    return out
