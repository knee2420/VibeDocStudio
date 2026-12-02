"""Auto-Index 산출물의 계약 (스키마 `kdeck/2`).

지식 덱은 네 기둥으로 이루어진다. 모든 층은 같은 앵커(원문 위치 + 공간 bbox) 위에 선다.

    표준 계층 AST  L0(Document) → L1(Division) → L2(Unit) → L3(Section) → L4(Clause) → L5(Typed Block)
    0층 Archive    원문을 계층 경계 + 크기 경계로 자른 조각 파일 (`archive/…/NN_slug.md`)
    1층 Card       조각 하나 = 카드 하나 (`C-SS-NN`). 요약 · 고밀도 요소 표(kind · bbox) · 밖으로(교차 링크) · 원문 앵커.
    2층 Index      섹션(로컬) 인덱스 → 루트 인덱스(지도 · 계층 목차 · 가로축 · 결손/상충 · 라우팅 표).

카드 id · 계층 nodeId · 앵커는 **결정적**이다. 같은 원문 · 같은 설정이면 다시 색인해도 같은 id 가 나온다.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Optional

SCHEMA_VERSION = "kdeck/2"
#: 카드 생성 프롬프트 · 결정적 추출 규칙이 바뀌면 올린다 (캐시 키에 들어간다).
CARD_RULES_VERSION = "cards/4"

Depth = Literal["structural", "enriched"]
HierarchyOrigin = Literal["declared", "typography", "dom", "synthetic"]
BlockRole = Literal[
    "paragraph",
    "table",
    "figure",
    "callout",
    "example",
    "warning",
    "checklist",
    "footnote",
    "code",
    "heading",
]
CrossLinkRelation = Literal[
    "resolution",
    "prerequisite",
    "followup",
    "scattered_conflict",
    "example",
    "reference",
]

ELEMENT_KINDS: tuple[str, ...] = (
    "개념",
    "원칙",
    "규칙",
    "요건",
    "구조",
    "아키텍처",
    "공식",
    "템플릿",
    "코드",
    "표",
    "도표",
    "절차",
    "사례",
    "지표",
    "비교",
    "예외",
    "주의",
    "도구",
    "인용",
    "참조",
)


def union_bboxes(boxes: list[list[int]]) -> Optional[list[int]]:
    valid = [b for b in boxes if isinstance(b, list) and len(b) >= 4]
    if not valid:
        return None
    return [
        min(b[0] for b in valid),
        min(b[1] for b in valid),
        max(b[2] for b in valid),
        max(b[3] for b in valid),
    ]


@dataclass(frozen=True)
class Anchor:
    """원문 위치. `source` 는 덱 원본 루트 기준 상대 경로, 줄은 1부터 (끝 포함).

    `bbox` 는 0..1000 정규화 `[ymin, xmin, ymax, xmax]`.
    `regions` 는 다중 쪽/블록 범위 `[{"page": int, "bbox": [y0, x0, y1, x1]}]`.
    """

    source: str
    line_start: int
    line_end: int
    page: Optional[int] = None
    bbox: Optional[tuple[int, int, int, int]] = None
    regions: tuple[dict[str, Any], ...] = ()
    printed_page: Optional[int] = None

    def label(self) -> str:
        base = f"{self.source}#p{self.page}" if self.page is not None else f"{self.source}#L{self.line_start}-L{self.line_end}"
        if self.bbox is not None:
            return f"{base}@bbox({','.join(str(x) for x in self.bbox)})"
        return base

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"source": self.source, "lines": [self.line_start, self.line_end], "page": self.page}
        if self.bbox is not None:
            out["bbox"] = list(self.bbox)
        if self.regions:
            out["regions"] = list(self.regions)
        if self.printed_page is not None:
            out["printedPage"] = self.printed_page
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Anchor":
        lines = data.get("lines") or [1, 1]
        raw_box = data.get("bbox")
        bbox = (int(raw_box[0]), int(raw_box[1]), int(raw_box[2]), int(raw_box[3])) if isinstance(raw_box, (list, tuple)) and len(raw_box) >= 4 else None
        regions = tuple(r for r in (data.get("regions") or []) if isinstance(r, dict))
        return cls(
            source=data["source"],
            line_start=int(lines[0]),
            line_end=int(lines[1]),
            page=data.get("page"),
            bbox=bbox,
            regions=regions,
            printed_page=data.get("printedPage"),
        )


@dataclass
class DocBlock:
    """L5 표준 내용 블록 — 계층(L0~L4)과 엄격히 분리된 본문 · 표 · 그림 · 콜아웃 · 유의사항 · 사례."""

    block_id: str
    doc_no: int
    role: BlockRole
    text: str
    subrole: str = ""
    page: Optional[int] = None
    printed_page: Optional[int] = None
    bbox: Optional[list[int]] = None
    line_start: int = 1
    line_end: int = 1
    node_id: str = ""
    card_id: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "blockId": self.block_id,
            "docNo": self.doc_no,
            "role": self.role,
            "text": self.text[:600],
            "lines": [self.line_start, self.line_end],
        }
        if self.subrole:
            out["subrole"] = self.subrole
        if self.page is not None:
            out["page"] = self.page
        if self.printed_page is not None:
            out["printedPage"] = self.printed_page
        if self.bbox is not None:
            out["bbox"] = self.bbox
        if self.node_id:
            out["nodeId"] = self.node_id
        if self.card_id:
            out["cardId"] = self.card_id
        if self.meta:
            out["meta"] = self.meta
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DocBlock":
        lines = data.get("lines") or [1, 1]
        raw_box = data.get("bbox")
        bbox = [int(x) for x in raw_box[:4]] if isinstance(raw_box, (list, tuple)) and len(raw_box) >= 4 else None
        return cls(
            block_id=str(data.get("blockId") or ""),
            doc_no=int(data.get("docNo") or 1),
            role=data.get("role") or "paragraph",
            text=str(data.get("text") or ""),
            subrole=str(data.get("subrole") or ""),
            page=data.get("page"),
            printed_page=data.get("printedPage"),
            bbox=bbox,
            line_start=int(lines[0]),
            line_end=int(lines[1]),
            node_id=str(data.get("nodeId") or ""),
            card_id=str(data.get("cardId") or ""),
            meta=dict(data.get("meta") or {}),
        )


@dataclass
class HierarchyNode:
    """표준 계층 AST 노드 (L0 Document · L1 Division · L2 Unit · L3 Section · L4 Clause)."""

    node_id: str
    doc_no: int
    level: int
    parent_id: str
    title: str
    origin: HierarchyOrigin
    source: str
    line_start: int
    line_end: int
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    printed_page_start: Optional[int] = None
    bbox: Optional[list[int]] = None
    children_ids: list[str] = field(default_factory=list)
    card_ids: list[str] = field(default_factory=list)
    block_counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "nodeId": self.node_id,
            "docNo": self.doc_no,
            "level": self.level,
            "parentId": self.parent_id,
            "title": self.title,
            "origin": self.origin,
            "source": self.source,
            "lines": [self.line_start, self.line_end],
        }
        if self.page_start is not None:
            out["pages"] = [self.page_start, self.page_end or self.page_start]
        if self.printed_page_start is not None:
            out["printedPage"] = self.printed_page_start
        if self.bbox is not None:
            out["bbox"] = self.bbox
        if self.children_ids:
            out["childrenIds"] = self.children_ids
        if self.card_ids:
            out["cardIds"] = self.card_ids
        if self.block_counts:
            out["blockCounts"] = self.block_counts
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HierarchyNode":
        lines = data.get("lines") or [1, 1]
        pages = data.get("pages")
        raw_box = data.get("bbox")
        bbox = [int(x) for x in raw_box[:4]] if isinstance(raw_box, (list, tuple)) and len(raw_box) >= 4 else None
        return cls(
            node_id=str(data["nodeId"]),
            doc_no=int(data.get("docNo") or 1),
            level=int(data.get("level") or 0),
            parent_id=str(data.get("parentId") or ""),
            title=str(data.get("title") or ""),
            origin=data.get("origin") or "declared",
            source=str(data.get("source") or ""),
            line_start=int(lines[0]),
            line_end=int(lines[1]),
            page_start=int(pages[0]) if isinstance(pages, list) and len(pages) >= 1 else None,
            page_end=int(pages[1]) if isinstance(pages, list) and len(pages) >= 2 else None,
            printed_page_start=data.get("printedPage"),
            bbox=bbox,
            children_ids=list(data.get("childrenIds") or []),
            card_ids=list(data.get("cardIds") or []),
            block_counts=dict(data.get("blockCounts") or {}),
        )


@dataclass
class SourceDoc:
    """정규화된 원문 하나 (줄 단위 텍스트 + 페이지 경계 + L5 공간 블록 + 표준 계층 AST)."""

    doc_no: int
    rel_path: str
    kind: str  # markdown | text | code | html | pdf | data | image
    text: str
    sha: str
    #: PDF 처럼 페이지가 있는 원문: 각 페이지가 시작하는 줄 번호(1부터)
    page_starts: tuple[int, ...] = ()
    title: str = ""
    #: 원본 절대 경로 (PDF 그림 크롭 · PyMuPDF 클립 검증에 사용, 직렬화되지 않음)
    source_path: str = ""
    #: L5 내용 블록 (표 · 그림 · 콜아웃 · 유의사항 · 본문 + bbox)
    blocks: list[DocBlock] = field(default_factory=list)
    #: 컴파일된 L0~L4 표준 계층 트리
    hierarchy: list[HierarchyNode] = field(default_factory=list)
    #: 인쇄 쪽번호 → PDF 실제 페이지 오프셋 (예: +8)
    page_offset: Optional[int] = None
    #: PDF 수집 단계에서 뽑힌 원시 메타 (임베디드 목차 · 스타일 클러스터 · 노이즈 통계 · 그림 목록)
    raw_meta: dict[str, Any] = field(default_factory=dict)

    def page_of(self, line: int) -> Optional[int]:
        if not self.page_starts:
            return None
        page = 1
        for idx, start in enumerate(self.page_starts, start=1):
            if line >= start:
                page = idx
        return page


@dataclass
class Segment:
    """0층 조각. 원문의 연속 구간 하나 (계층 노드와 공간 블록에 묶인다)."""

    segment_id: str  # S-<doc_no:03d>-<seq:03d>
    doc_no: int
    seq: int
    heading_path: list[str]
    anchor: Anchor
    text: str
    sha: str
    archive_path: str = ""  # 덱 루트 기준 상대 경로
    #: 아카이브 파일에서 본문이 시작하는 줄 (프론트매터 다음)
    archive_body_line: int = 1
    #: 이 조각이 소속된 표준 계층 노드 id (L1~L4)
    node_id: str = ""
    #: 이 조각 안에 포함된 L5 공간 블록들
    blocks: list[DocBlock] = field(default_factory=list)

    @property
    def title(self) -> str:
        return self.heading_path[-1] if self.heading_path else f"조각 {self.seq}"

    def to_dict(self) -> dict[str, Any]:
        out = {
            "segmentId": self.segment_id,
            "docNo": self.doc_no,
            "seq": self.seq,
            "headingPath": self.heading_path,
            "anchor": self.anchor.to_dict(),
            "sha": self.sha,
            "chars": len(self.text),
            "archivePath": self.archive_path,
            "archiveBodyLine": self.archive_body_line,
        }
        if self.node_id:
            out["nodeId"] = self.node_id
        return out


@dataclass
class Element:
    """카드의 원자 요소 한 줄 — id · kind · 이름 · 설명 · 원문 줄 · (있으면) 페이지/bbox."""

    name: str
    detail: str = ""
    line: Optional[int] = None
    origin: Literal["table", "figure", "definition", "list", "code", "heading", "callout", "warning", "llm"] = "list"
    element_id: str = ""
    kind: str = ""
    page: Optional[int] = None
    bbox: Optional[list[int]] = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {k: v for k, v in asdict(self).items() if v not in (None, "", [])}
        if "element_id" in out:
            out["id"] = out.pop("element_id")
        return out


AssetKind = Literal["table", "figure", "code"]


@dataclass
class Asset:
    """표 · 그림 · 코드 블록 — 본문 문장보다 놓치기 쉬운 요소라 따로 목록을 만든다.

    id: `T-SS-NN`(표) · `F-SS-NN`(그림) · `X-SS-NN`(코드).
    """

    asset_id: str
    kind: AssetKind
    card_id: str
    caption: str
    #: 표: 헤더 줄 · 그림: 대체 텍스트 / 멀티모달 비전 요약 · 코드: 언어 + 첫 줄들
    summary: str
    anchor: Anchor
    #: 표의 열 이름 · 그림 파일 경로 · 코드 언어 등
    columns: list[str] = field(default_factory=list)
    rows: int = 0
    target: str = ""  # 그림 파일 경로 / URL / pdf-image:pN-M
    #: 표의 첫 열 값들(행 이름) — "X 행의 값은?" 같은 질문을 색인만으로 좁힌다
    row_keys: list[str] = field(default_factory=list)
    #: 0..1000 정규화 좌표 [ymin, xmin, ymax, xmax]
    bbox: Optional[list[int]] = None
    #: 덱 내부 크롭 PNG 상대 경로 (예: figures/F-02-04-1.png)
    crop_path: str = ""
    #: 멀티모달 LLM 이 해석한 그림의 시각적 구조 · 내용 요약
    visual_summary: str = ""
    #: 소속 계층 노드 id
    node_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "assetId": self.asset_id,
            "kind": self.kind,
            "cardId": self.card_id,
            "caption": self.caption,
            "summary": self.summary,
            "anchor": self.anchor.to_dict(),
            "columns": self.columns,
            "rows": self.rows,
            "target": self.target,
            "rowKeys": self.row_keys,
        }
        if self.bbox is not None:
            out["bbox"] = self.bbox
        if self.crop_path:
            out["cropPath"] = self.crop_path
        if self.visual_summary:
            out["visualSummary"] = self.visual_summary
        if self.node_id:
            out["nodeId"] = self.node_id
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Asset":
        raw_box = data.get("bbox")
        bbox = [int(x) for x in raw_box[:4]] if isinstance(raw_box, (list, tuple)) and len(raw_box) >= 4 else None
        return cls(
            asset_id=data["assetId"],
            kind=data.get("kind", "table"),
            card_id=data.get("cardId", ""),
            caption=data.get("caption", ""),
            summary=data.get("summary", ""),
            anchor=Anchor.from_dict(data["anchor"]),
            columns=list(data.get("columns") or []),
            rows=int(data.get("rows", 0)),
            target=data.get("target", ""),
            row_keys=list(data.get("rowKeys") or []),
            bbox=bbox,
            crop_path=str(data.get("cropPath") or ""),
            visual_summary=str(data.get("visualSummary") or ""),
            node_id=str(data.get("nodeId") or ""),
        )


@dataclass
class CrossLink:
    """`# 밖으로` 의미적 교차 연결 (해상도 차이 · 전제/후속 · 흩어짐/모순)."""

    target_card_id: str
    relation: CrossLinkRelation = "reference"
    note: str = ""
    target_element: str = ""
    target_page: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "targetCardId": self.target_card_id,
            "relation": self.relation,
            "note": self.note,
        }
        if self.target_element:
            out["targetElement"] = self.target_element
        if self.target_page is not None:
            out["targetPage"] = self.target_page
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CrossLink":
        return cls(
            target_card_id=str(data.get("targetCardId") or ""),
            relation=data.get("relation") or "reference",
            note=str(data.get("note") or ""),
            target_element=str(data.get("targetElement") or ""),
            target_page=data.get("targetPage"),
        )


@dataclass
class Card:
    card_id: str  # C-<section:02d>-<seq:02d>
    section_id: str  # SEC-<nn>
    segment_id: str
    title: str
    heading_path: list[str]
    summary: str
    elements: list[Element]
    keywords: list[str]
    questions: list[str]
    anchor: Anchor
    archive_path: str
    links_out: list[str] = field(default_factory=list)
    #: 같은 것을 가리키는 다른 표현 (약어 · 한국어 표기 · 흔한 오기)
    aliases: list[str] = field(default_factory=list)
    asset_ids: list[str] = field(default_factory=list)
    #: structural(결정적 추출만) | enriched(LLM 보강)
    depth: Depth = "structural"
    #: LLM 이 낸 요소 중 원문에서 확인되지 않아 버린 수 (품질 게이트)
    dropped_elements: int = 0
    #: 소속 표준 계층 노드 id
    node_id: str = ""
    #: 의미적 교차 연결 (`# 밖으로`)
    cross_links: list[CrossLink] = field(default_factory=list)
    #: 이 카드가 품은 특수 역할 표식 (예: callout:KEYPOINT, warning:유의사항, example)
    role_tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "cardId": self.card_id,
            "sectionId": self.section_id,
            "segmentId": self.segment_id,
            "title": self.title,
            "headingPath": self.heading_path,
            "summary": self.summary,
            "elements": [e.to_dict() for e in self.elements],
            "keywords": self.keywords,
            "questions": self.questions,
            "aliases": self.aliases,
            "assetIds": self.asset_ids,
            "anchor": self.anchor.to_dict(),
            "archivePath": self.archive_path,
            "linksOut": self.links_out,
            "depth": self.depth,
            "droppedElements": self.dropped_elements,
        }
        if self.node_id:
            out["nodeId"] = self.node_id
        if self.cross_links:
            out["crossLinks"] = [cl.to_dict() for cl in self.cross_links]
        if self.role_tags:
            out["roleTags"] = self.role_tags
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Card":
        return cls(
            card_id=data["cardId"],
            section_id=data["sectionId"],
            segment_id=data["segmentId"],
            title=data.get("title", ""),
            heading_path=list(data.get("headingPath") or []),
            summary=data.get("summary", ""),
            elements=[Element(**_element_kwargs(e)) for e in data.get("elements") or []],
            keywords=list(data.get("keywords") or []),
            questions=list(data.get("questions") or []),
            aliases=list(data.get("aliases") or []),
            asset_ids=list(data.get("assetIds") or []),
            anchor=Anchor.from_dict(data["anchor"]),
            archive_path=data.get("archivePath", ""),
            links_out=list(data.get("linksOut") or []),
            depth=data.get("depth", "structural"),
            dropped_elements=int(data.get("droppedElements", 0)),
            node_id=str(data.get("nodeId") or ""),
            cross_links=[CrossLink.from_dict(cl) for cl in data.get("crossLinks") or [] if isinstance(cl, dict)],
            role_tags=list(data.get("roleTags") or []),
        )


def _element_kwargs(data: dict[str, Any]) -> dict[str, Any]:
    raw_box = data.get("bbox")
    bbox = [int(x) for x in raw_box[:4]] if isinstance(raw_box, (list, tuple)) and len(raw_box) >= 4 else None
    return {
        "name": data.get("name", ""),
        "detail": data.get("detail", ""),
        "line": data.get("line"),
        "origin": data.get("origin", "list"),
        "element_id": str(data.get("id") or data.get("element_id") or ""),
        "kind": str(data.get("kind") or ""),
        "page": data.get("page"),
        "bbox": bbox,
    }


@dataclass
class Section:
    section_id: str
    title: str
    source: str
    card_ids: list[str]
    description: str = ""
    keywords: list[str] = field(default_factory=list)
    #: 같은 키워드를 공유하는 다른 섹션 (가로축)
    related: list[str] = field(default_factory=list)
    #: 연결된 최상위 계층 노드 id (L1/L2)
    node_id: str = ""
    #: 로컬 인덱스 판단 (`# 이 섹션은`: 분량 쏠림 · 성격 · 용도)
    judgment: str = ""
    #: 페이지 범위 [start, end]
    pages: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "sectionId": self.section_id,
            "title": self.title,
            "source": self.source,
            "cardIds": self.card_ids,
            "description": self.description,
            "keywords": self.keywords,
            "related": self.related,
        }
        if self.node_id:
            out["nodeId"] = self.node_id
        if self.judgment:
            out["judgment"] = self.judgment
        if self.pages:
            out["pages"] = self.pages
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Section":
        return cls(
            section_id=data["sectionId"],
            title=data.get("title", ""),
            source=data.get("source", ""),
            card_ids=list(data.get("cardIds") or []),
            description=data.get("description", ""),
            keywords=list(data.get("keywords") or []),
            related=list(data.get("related") or []),
            node_id=str(data.get("nodeId") or ""),
            judgment=str(data.get("judgment") or ""),
            pages=list(data.get("pages") or []),
        )


@dataclass
class DeckSynthesis:
    """루트 전역 종합 산출물 (`pipeline_96` 의 `# 이 자료는` · `# 가로축` · `# ⚠️ 결손·상충` · `# 어디로 갈지`)."""

    overview: str = ""
    cross_cutting_axes: list[dict[str, Any]] = field(default_factory=list)
    defects_and_conflicts: list[dict[str, Any]] = field(default_factory=list)
    routing_guide: list[dict[str, Any]] = field(default_factory=list)
    generated_by: str = "deterministic"

    def to_dict(self) -> dict[str, Any]:
        return {
            "overview": self.overview,
            "crossCuttingAxes": self.cross_cutting_axes,
            "defectsAndConflicts": self.defects_and_conflicts,
            "routingGuide": self.routing_guide,
            "generatedBy": self.generated_by,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "DeckSynthesis":
        if not isinstance(data, dict):
            return cls()
        return cls(
            overview=str(data.get("overview") or ""),
            cross_cutting_axes=list(data.get("crossCuttingAxes") or []),
            defects_and_conflicts=list(data.get("defectsAndConflicts") or []),
            routing_guide=list(data.get("routingGuide") or []),
            generated_by=str(data.get("generatedBy") or "deterministic"),
        )


@dataclass(frozen=True)
class ScopeProfile:
    """무엇을 색인할지 (선별 · 조각 경계 · 대용량 상한)."""

    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    #: 1,000~2,000p 대용량 PDF 도 수용하도록 본문 상한을 16MB 로 넉넉히 잡는다
    max_file_bytes: int = 16 * 1024 * 1024
    #: 조각 크기 경계 (문자 수)
    min_segment_chars: int = 500
    max_segment_chars: int = 3200

    def to_dict(self) -> dict[str, Any]:
        return {
            "include": list(self.include),
            "exclude": list(self.exclude),
            "maxFileBytes": self.max_file_bytes,
            "minSegmentChars": self.min_segment_chars,
            "maxSegmentChars": self.max_segment_chars,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ScopeProfile":
        data = data or {}
        return cls(
            include=tuple(data.get("include") or ()),
            exclude=tuple(data.get("exclude") or ()),
            max_file_bytes=int(data.get("maxFileBytes") or 16 * 1024 * 1024),
            min_segment_chars=int(data.get("minSegmentChars") or 500),
            max_segment_chars=int(data.get("maxSegmentChars") or 3200),
        )


#: LLM 카드 보강의 출력 계약 (`--json-schema` 로 강제하고, 받은 뒤에도 다시 검증한다).
CARD_BATCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "cards": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "segmentId": {"type": "string"},
                    "title": {"type": "string"},
                    "summary": {"type": "string"},
                    "elements": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "kind": {"type": "string"},
                                "detail": {"type": "string"},
                            },
                            "required": ["name", "detail"],
                        },
                    },
                    "keywords": {"type": "array", "items": {"type": "string"}},
                    "aliases": {"type": "array", "items": {"type": "string"}},
                    "questions": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["segmentId", "summary", "elements", "keywords"],
            },
        }
    },
    "required": ["cards"],
}

#: 전역 종합(Synthesis) 패스 출력 계약 (`# 이 자료는` · `# 가로축` · `# ⚠️ 결손·상충` · `# 밖으로` · `# 어디로 갈지`)
SYNTHESIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "overview": {"type": "string"},
        "sectionJudgments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sectionId": {"type": "string"},
                    "judgment": {"type": "string"},
                },
                "required": ["sectionId", "judgment"],
            },
        },
        "crossCuttingAxes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "cardIds": {"type": "array", "items": {"type": "string"}},
                    "judgment": {"type": "string"},
                },
                "required": ["title", "cardIds", "judgment"],
            },
        },
        "crossLinks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "fromCardId": {"type": "string"},
                    "toCardId": {"type": "string"},
                    "relation": {"type": "string"},
                    "note": {"type": "string"},
                },
                "required": ["fromCardId", "toCardId", "relation", "note"],
            },
        },
        "defectsAndConflicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "severity": {"type": "string"},
                    "title": {"type": "string"},
                    "cardIds": {"type": "array", "items": {"type": "string"}},
                    "detail": {"type": "string"},
                },
                "required": ["title", "detail"],
            },
        },
        "routingGuide": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "need": {"type": "string"},
                    "cardIds": {"type": "array", "items": {"type": "string"}},
                    "note": {"type": "string"},
                },
                "required": ["need", "cardIds"],
            },
        },
    },
    "required": ["overview", "crossCuttingAxes"],
}
