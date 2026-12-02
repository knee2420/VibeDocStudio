"""문서 전체 종합 패스 (`pipeline_96` Synthesis + `# 밖으로` 교차 링크 + 그림 시각 요약).

`assemble()` 직후에 실행되어, 개별 카드만으로는 보이지 않는 문서 전체의 맥락을 생성한다:
  - `# 이 자료는` (`overview`)
  - 섹션별 `# 이 섹션은` 1줄 판단 (`Section.judgment`)
  - `# 가로축` (`cross_cutting_axes`) — 여러 섹션에 걸친 교차 주제 · 카드 · 페이지 매핑
  - `# 밖으로` (`Card.cross_links`) — 명시적 쪽/장/부록/요구사항코드 참조 + 개념 교차 연결
  - `# ⚠️ 결손·상충` (`defects_and_conflicts`) — 예외/별도 산정/코드 비대칭/미해결 참조 감지
  - `# 어디로 갈지` (`routing_guide`) — 실무 상황별 최단 진입 라우팅 표
  - 그림 자산 시각 요약 (`Asset.visual_summary`) — 결정적 문맥 요약 + (선택) 멀티모달 비전 캐시 보강
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Optional

from .assemble import DeckBuild
from .contracts import (
    CARD_RULES_VERSION,
    SYNTHESIS_SCHEMA,
    Card,
    CrossLink,
    DeckSynthesis,
    DocBlock,
    HierarchyNode,
    Section,
    SourceDoc,
)
from .enrich import CardEnricher, EnrichmentCache
from .trace import PipelineTracer

logger = logging.getLogger(__name__)

_REQ_CODE_RE = re.compile(r"\b(SFR|PER|ECR|INR|DAR|TER|SER|QUR|COR|PMR|PSR|MPR|MHR|CNR|ENR)-(\d{3})\b")
_CHAPTER_REF_RE = re.compile(r"(?:Chapter|제)\s*(\d{1,2})\s*(?:장)?", re.I)
_APPENDIX_REF_RE = re.compile(r"(부록|별첨|붙임)\s*(\d{1,2})")
_PAGE_REF_RE = re.compile(r"(?:\bp\.?\s*(\d{1,4})\b|(\d{1,4})\s*쪽|페이지\s*(\d{1,4}))", re.I)
_EXCEPTION_SIGNAL_RE = re.compile(
    r"(기능점수\s*외|별도\s*(?:산정|투입|비용|협의|계약)|추가적인\s*인력|예외적으로|제외한다|포함하지\s*않)",
)

# 도메인 중립 교차 주제 시드 (문서 내에 실제로 2개 이상 섹션에서 등장할 때만 활성화)
_CROSS_AXIS_SEEDS: list[tuple[str, str, tuple[str, ...]]] = [
    (
        "기능점수 · 사업대가 산정",
        "기능점수(FP) 산정 · 간이법 · 보정계수 · 이윤/경비 및 사업대가 계산 기준",
        ("기능점수", "간이법", "사업대가", "개발비", "fp", "단가", "이윤"),
    ),
    (
        "보정계수 · 비기능 요구 반영",
        "비기능 요구사항이 SW규모·연계복잡성·성능·운영환경·보안 보정계수 및 별도 인력에 미치는 영향",
        ("보정계수", "비기능", "연계복잡성", "운영환경", "호환성", "별도 인력", "추가적인 인력"),
    ),
    (
        "보안 · 개인정보 · 가명처리",
        "접근통제 · 암호화 · 개인정보보호 · 가명처리 · 원격개발 보안 및 법령 준수",
        ("보안", "암호화", "개인정보", "가명처리", "접근통제", "취약점", "ser"),
    ),
    (
        "인터페이스 · 시스템 연계",
        "내·외부 시스템 연계 방식 · API/표준 프로토콜 · 연계복잡성 보정",
        ("인터페이스", "연계", "api", "프로토콜", "송수신", "inr"),
    ),
    (
        "데이터 · 데이터베이스 · 이관",
        "데이터 모델링 · DB 구축 · 데이터 품질 · 이관 및 DB 구축비 별도 산정 예외",
        ("데이터베이스", "데이터", "이관", "db", "정합성", "dar"),
    ),
    (
        "성능 · 품질 · 테스트 검증",
        "응답시간 · 동시접속 · 가용성 · 시험/테스트 및 품질 보증 기준",
        ("성능", "응답시간", "테스트", "시험", "품질", "가용성", "per", "ter", "qur"),
    ),
    (
        "제약사항 · 법령 · 표준 준수",
        "표준프레임워크 · 웹접근성 · 호환성 · 법령/지침 및 지적재산권 제약",
        ("제약", "표준프레임워크", "웹접근성", "지침", "법령", "하자담보", "cor"),
    ),
    (
        "프로젝트 관리 · 지원 · 사업기간",
        "일정/위험/품질관리 · 산출물 · 교육/기술이전 · 적정 사업기간 산정",
        ("프로젝트 관리", "프로젝트 지원", "산출물", "교육", "기술이전", "사업기간", "pmr", "psr"),
    ),
    (
        "제안서 작성 · 평가 · 입찰 절차",
        "제안서 목차 · 세부 작성지침 · 기술성 평가기준 · 제출서류 및 입찰 유의사항",
        ("제안서", "평가기준", "입찰", "제출서류", "배점", "평가방법"),
    ),
]


def _card_text(card: Card, seg_by_id: dict[str, Any]) -> str:
    seg = seg_by_id.get(card.segment_id)
    if seg is not None:
        return seg.text
    return " ".join([card.title, card.summary, *(e.name + " " + e.detail for e in card.elements)])


def _section_page_span(sec: Section, cards_by_id: dict[str, Card]) -> list[int] | None:
    if sec.pages:
        return sec.pages
    pages = [cards_by_id[cid].anchor.page for cid in sec.card_ids if cid in cards_by_id and cards_by_id[cid].anchor.page]
    if not pages:
        return None
    return [min(pages), max(pages)]


def _build_section_judgments(build: DeckBuild) -> None:
    cards_by_id = {c.card_id: c for c in build.cards}
    blocks_by_card: dict[str, list[DocBlock]] = defaultdict(list)
    for b in build.blocks:
        if b.card_id:
            blocks_by_card[b.card_id].append(b)

    for sec in build.sections:
        sec_cards = [cards_by_id[cid] for cid in sec.card_ids if cid in cards_by_id]
        sec_blocks = [b for cid in sec.card_ids for b in blocks_by_card.get(cid, ())]
        kp = sum(1 for b in sec_blocks if b.role == "callout" and b.subrole == "KEYPOINT")
        warn = sum(1 for b in sec_blocks if b.role == "warning")
        ex = sum(1 for b in sec_blocks if b.role == "example")
        tbl = sum(1 for b in sec_blocks if b.role == "table")
        fig = sum(1 for b in sec_blocks if b.role == "figure")

        span = _section_page_span(sec, cards_by_id)
        sec.pages = span
        badges: list[str] = []
        if span:
            badges.append(f"p.{span[0]}-{span[1]}" if span[0] != span[1] else f"p.{span[0]}")
        if kp:
            badges.append(f"KEYPOINT {kp}")
        if warn:
            badges.append(f"유의사항 {warn}")
        if ex:
            badges.append(f"사례 {ex}")
        if tbl:
            badges.append(f"표 {tbl}")
        if fig:
            badges.append(f"그림 {fig}")

        core = sec.description.strip()
        if len(core) > 130:
            core = core[:127] + "…"
        prefix = f"[{', '.join(badges)}] " if badges else ""
        sec.judgment = f"{prefix}{core}" if core else f"{prefix}{sec.title} ({len(sec_cards)}개 카드)"


def _build_cross_links(build: DeckBuild) -> int:
    """각 카드의 `# 밖으로` 교차 링크(명시 참조 · 부록/장 참조 · 핵심 개념 연결)를 구성한다."""
    cards_by_id = {c.card_id: c for c in build.cards}
    seg_by_id = {s.segment_id: s for s in build.segments}

    # 빠른 룩업 인덱스: 페이지 → 카드, 장번호 → 첫 카드, 부록번호 → 첫 카드, 요구사항코드 → 카드
    cards_by_page: dict[int, list[Card]] = defaultdict(list)
    chapter_first_card: dict[int, Card] = {}
    appendix_first_card: dict[tuple[str, int], Card] = {}
    req_code_cards: dict[str, Card] = {}

    for c in build.cards:
        if c.anchor.page is not None:
            cards_by_page[c.anchor.page].append(c)
        hp = " ".join(c.heading_path)
        cm = re.search(r"(?:Chapter|제)\s*(\d{1,2})\b", hp, re.I)
        if cm:
            ch_no = int(cm.group(1))
            chapter_first_card.setdefault(ch_no, c)
        am = _APPENDIX_REF_RE.search(hp)
        if am:
            key = (am.group(1), int(am.group(2)))
            # 앞표지/안내(p.1~8)의 부록 소개보다 실제 부록 본문(더 뒤쪽 카드/페이지)을 우선 앵커로 선택
            prev = appendix_first_card.get(key)
            if prev is None or ((c.anchor.page or 0) > 15 and (prev.anchor.page or 0) <= 15):
                appendix_first_card[key] = c
        for rm in _REQ_CODE_RE.finditer(c.title + " " + " ".join(e.name for e in c.elements[:8])):
            code = f"{rm.group(1)}-{rm.group(2)}"
            req_code_cards.setdefault(code, c)

    # 개념 앵커 카드 탐색 (예: 보정계수 정의, 기능점수 가중치, 연계복잡성, DB 구축비, 부록 1 등)
    concept_anchors: dict[str, list[Card]] = defaultdict(list)
    concept_patterns: list[tuple[str, str, re.Pattern[str]]] = [
        ("보정계수", "constrains", re.compile(r"보정계수|비기능.*대가|SW\s*규모|연계\s*복잡성")),
        ("기능점수", "extends", re.compile(r"기능점수\s*산정|FP\s*가중치|간이법\s*가중치|기능유형별\s*평균")),
        ("별도비용", "exception_in", re.compile(r"데이터베이스\s*구축비|별도\s*투입인력|기능점수\s*외|직접경비")),
        ("부록1", "detail_in", re.compile(r"부록\s*1.*기능점수|기능점수\s*전환을\s*위한")),
    ]
    for c in build.cards:
        txt = _card_text(c, seg_by_id)
        head_sum = f"{c.title} {' '.join(c.heading_path)} {c.summary}"
        for cname, _, rx in concept_patterns:
            if cname == "부록1" and c.anchor.page is not None and c.anchor.page <= 15:
                continue
            if rx.search(head_sum) or len(rx.findall(txt)) >= 2:
                if len(concept_anchors[cname]) < 6:
                    concept_anchors[cname].append(c)
    if ("부록", 1) in appendix_first_card:
        concept_anchors["부록1"].insert(0, appendix_first_card[("부록", 1)])

    # 문서별 pageOffset (가장 첫 PDF 기준)
    default_offset = next(iter(build.page_offsets.values()), 0) if build.page_offsets else 0
    total_links = 0

    for c in build.cards:
        txt = _card_text(c, seg_by_id)
        existing_targets = {cl.target_card_id for cl in c.cross_links}

        def add_link(target: Card, relation: str, note: str) -> None:
            nonlocal total_links
            if target.card_id == c.card_id or target.card_id in existing_targets:
                return
            if len(c.cross_links) >= 8:
                return
            c.cross_links.append(CrossLink(
                target_card_id=target.card_id,
                relation=relation,
                note=note[:120],
                target_page=target.anchor.page,
            ))
            existing_targets.add(target.card_id)
            if target.card_id not in c.links_out:
                c.links_out.append(target.card_id)
            total_links += 1

        # 1) 명시적 Chapter / 제N장 참조
        for m in _CHAPTER_REF_RE.finditer(txt):
            ch_no = int(m.group(1))
            tgt = chapter_first_card.get(ch_no)
            if tgt and tgt.section_id != c.section_id:
                add_link(tgt, "references", f"본문에서 Chapter {ch_no} ({tgt.title}) 참조")

        # 2) 명시적 부록/별첨/붙임 참조
        for m in _APPENDIX_REF_RE.finditer(txt):
            key = (m.group(1), int(m.group(2)))
            tgt = appendix_first_card.get(key)
            if tgt and tgt.card_id != c.card_id:
                add_link(tgt, "detail_in", f"본문에서 {m.group(1)} {m.group(2)} ({tgt.title}) 참조")

        # 3) 명시적 쪽 참조 (예: p.38, 33쪽)
        for m in _PAGE_REF_RE.finditer(txt):
            raw_p = int(m.group(1) or m.group(2) or m.group(3))
            if raw_p < 1 or raw_p > 2000:
                continue
            cand_pages = [raw_p + default_offset, raw_p] if default_offset else [raw_p]
            for cp in cand_pages:
                if cp != c.anchor.page and cp in cards_by_page:
                    tgt = cards_by_page[cp][0]
                    if tgt.card_id != c.card_id:
                        add_link(tgt, "references", f"본문 쪽 참조 (p.{cp}: {tgt.title})")
                    break

        # 4) 요구사항 고유번호 교차 참조 (예: ECR-003, SER-001)
        for m in _REQ_CODE_RE.finditer(txt):
            code = f"{m.group(1)}-{m.group(2)}"
            tgt = req_code_cards.get(code)
            if tgt and tgt.card_id != c.card_id:
                add_link(tgt, "references", f"요구사항 {code} 연관 참조")

        # 5) 핵심 개념 교차 브릿지 (예: 간이법/기능점수/보정계수/별도 인력)
        if any(k in txt for k in ("보정계수", "기능점수", "간이법", "사업대가")):
            for cname, rel, _ in concept_patterns:
                for tgt in concept_anchors.get(cname, ()):
                    if tgt.card_id != c.card_id and (tgt.section_id != c.section_id or (tgt.anchor.page != c.anchor.page)):
                        add_link(tgt, rel, f"가로축 연결({cname}): {tgt.title}")
                        break

        # 6) 예외·별도 산정 조항이 있는 카드는 같은 섹션/부록의 관련 기준 카드와 연결
        if _EXCEPTION_SIGNAL_RE.search(txt):
            for tgt in concept_anchors.get("별도비용", ())[:2]:
                if tgt.card_id != c.card_id:
                    add_link(tgt, "exception_in", f"예외/별도 산정 근거: {tgt.title}")

    return total_links


def _build_cross_cutting_axes(build: DeckBuild) -> list[dict[str, Any]]:
    """여러 섹션에 걸쳐 반복 등장하는 가로축(교차 주제) 목록을 추출한다."""
    seg_by_id = {s.segment_id: s for s in build.segments}
    axes: list[dict[str, Any]] = []

    # 1) 시드 기반 도메인-중립 가로축 탐지
    for axis_name, desc, kws in _CROSS_AXIS_SEEDS:
        matched_cards: list[Card] = []
        matched_sections: set[str] = set()
        for c in build.cards:
            hay = (c.title + " " + c.summary + " " + " ".join(c.keywords) + " " + _card_text(c, seg_by_id)[:1200]).lower()
            hits = sum(1 for kw in kws if kw in hay)
            if hits >= 2 or (len(kws) <= 5 and hits >= 1 and any(kw in c.title.lower() for kw in kws)):
                matched_cards.append(c)
                matched_sections.add(c.section_id)
        if (len(matched_sections) >= 2 and len(matched_cards) >= 2) or (len(build.sections) == 1 and len(matched_cards) >= 1 and sum(1 for kw in kws if kw in " ".join(_card_text(c, seg_by_id).lower() for c in matched_cards)) >= 2):
            pages = sorted({c.anchor.page for c in matched_cards if c.anchor.page is not None})
            axes.append({
                "axis": axis_name,
                "description": desc,
                "cardIds": [c.card_id for c in matched_cards[:18]],
                "sectionIds": sorted(matched_sections)[:12],
                "pages": pages[:20],
                "cardCount": len(matched_cards),
            })

    # 2) 데이터 주도 가로축 (시드에 없는 문서 고유 핵심어가 3개 이상 섹션에 등장할 때 보강)
    kw_sections: dict[str, set[str]] = defaultdict(set)
    kw_cards: dict[str, list[Card]] = defaultdict(list)
    for c in build.cards:
        for kw in c.keywords[:10]:
            k = kw.strip().lower()
            if len(k) < 2:
                continue
            kw_sections[k].add(c.section_id)
            kw_cards[k].append(c)

    existing_labels = " ".join(a["axis"] for a in axes).lower()
    for kw, secs in sorted(kw_sections.items(), key=lambda kv: (-len(kv[1]), -len(kw_cards[kv[0]])))[:20]:
        if len(secs) < 2 or kw in existing_labels or len(axes) >= 12:
            continue
        cs = kw_cards[kw]
        pages = sorted({c.anchor.page for c in cs if c.anchor.page is not None})
        axes.append({
            "axis": f"공통 주제: {kw}",
            "description": f"{len(secs)}개 섹션에 걸쳐 반복 등장하는 핵심 개념 `{kw}`",
            "cardIds": [c.card_id for c in cs[:12]],
            "sectionIds": sorted(secs)[:10],
            "pages": pages[:15],
            "cardCount": len(cs),
        })

    axes.sort(key=lambda a: (-a.get("cardCount", 0), a["axis"]))
    return axes[:12]


def _detect_defects_and_conflicts(build: DeckBuild, docs: list[SourceDoc]) -> list[dict[str, Any]]:
    """`# ⚠️ 결손·상충` 자동 탐지 (예외 조항 · 요구사항 코드 비대칭 · 미해결 참조 · 비대 노드)."""
    findings: list[dict[str, Any]] = []
    seg_by_id = {s.segment_id: s for s in build.segments}

    # 1) 요구사항 코드 분포 분석 (예: ECR 안에 기능/UI/LLM 요구가 숨어 있는데 SFR 이 없는 실무 함정 감지!)
    req_counts: Counter[str] = Counter()
    ecr_hidden_func_cards: list[Card] = []
    for c in build.cards:
        txt = _card_text(c, seg_by_id)
        for rm in _REQ_CODE_RE.finditer(txt):
            req_counts[rm.group(1)] += 1
        if "ECR-" in txt and any(k in txt for k in ("기능요구", "UI", "화면", "LLM", "가명처리", "AI", "포털")):
            ecr_hidden_func_cards.append(c)

    if req_counts and req_counts.get("ECR", 0) >= 2 and req_counts.get("SFR", 0) == 0 and ecr_hidden_func_cards:
        findings.append({
            "kind": "code_asymmetry",
            "severity": "high",
            "note": (
                f"문서에 SFR(기능 요구사항) 코드가 별도로 없고 ECR({req_counts['ECR']}건) 내부에 "
                "기능·UI·LLM·데이터 성격 요구가 혼재되어 있음 — 기능 요구사항 기준(SFR)도 함께 대조 필요"
            ),
            "cardIds": [c.card_id for c in ecr_hidden_func_cards[:6]],
            "pages": sorted({c.anchor.page for c in ecr_hidden_func_cards if c.anchor.page is not None})[:8],
        })

    # 2) 예외 · 별도 산정 · 기능점수 외 조항 감지
    exc_cards: list[Card] = []
    for c in build.cards:
        txt = _card_text(c, seg_by_id)
        if _EXCEPTION_SIGNAL_RE.search(txt):
            exc_cards.append(c)
    if exc_cards:
        findings.append({
            "kind": "exception_clause",
            "severity": "medium",
            "note": f"본문 표준 규칙 외 '별도 산정 / 기능점수 외 추가 인력 / 예외' 조항이 {len(exc_cards)}개 카드에 분산 기재됨",
            "cardIds": [c.card_id for c in exc_cards[:8]],
            "pages": sorted({c.anchor.page for c in exc_cards if c.anchor.page is not None})[:10],
        })

    # 3) 계층 Linter 경고 승격 (미매칭 TOC · 비대 리프 노드)
    for d in docs:
        s1 = d.raw_meta.get("stage1") or {}
        if s1.get("declaredCount") and s1.get("declaredMatched", 0) < s1["declaredCount"]:
            missed = s1["declaredCount"] - s1["declaredMatched"]
            findings.append({
                "kind": "toc_gap",
                "severity": "low",
                "note": f"`{d.rel_path}` 선언 목차 {s1['declaredCount']}건 중 {missed}건 본문 앵커 미매칭",
                "cardIds": [],
                "pages": [],
            })
        s4 = d.raw_meta.get("stage4") or {}
        if s4.get("oversizedLeaves", 0) > 0:
            samples = ", ".join(s.get("title", "") for s in s4.get("oversizedSamples", [])[:3])
            findings.append({
                "kind": "oversized_leaf",
                "severity": "low",
                "note": f"`{d.rel_path}` 35쪽 초과 비대 리프 노드 {s4['oversizedLeaves']}건 ({samples})",
                "cardIds": [],
                "pages": [],
            })

    return findings


def _build_routing_guide(build: DeckBuild, axes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`# 어디로 갈지` 실무 상황별 최단 진입 라우팅 표."""
    routes: list[dict[str, Any]] = []
    blocks_by_sec: dict[str, Counter[str]] = defaultdict(Counter)
    card_to_sec = {c.card_id: c.section_id for c in build.cards}
    for b in build.blocks:
        sid = card_to_sec.get(b.card_id)
        if not sid:
            continue
        key = f"{b.role}:{b.subrole}" if b.subrole else b.role
        blocks_by_sec[sid][key] += 1

    # 1) KEYPOINT 집중 섹션
    kp_secs = sorted(
        ((sid, cnt["callout:KEYPOINT"]) for sid, cnt in blocks_by_sec.items() if cnt["callout:KEYPOINT"] > 0),
        key=lambda x: -x[1],
    )
    if kp_secs:
        routes.append({
            "situation": "핵심 요약(KEYPOINT)만 빠르게 훑고 싶을 때",
            "targets": [sid for sid, _ in kp_secs[:6]],
            "hint": f"knowledge.filter_blocks(roles=['callout:KEYPOINT']) — 총 {sum(n for _, n in kp_secs)}개",
        })

    # 2) 작성 시 유의사항 · 주의 조항 집중 섹션
    warn_secs = sorted(
        ((sid, cnt["warning:유의사항"] + cnt["warning"]) for sid, cnt in blocks_by_sec.items() if (cnt["warning:유의사항"] + cnt["warning"]) > 0),
        key=lambda x: -x[1],
    )
    if warn_secs:
        routes.append({
            "situation": "작성 시 유의사항 · 누락/실수 방지 체크리스트를 확인할 때",
            "targets": [sid for sid, _ in warn_secs[:6]],
            "hint": f"knowledge.filter_blocks(roles=['warning']) — 총 {sum(n for _, n in warn_secs)}개",
        })

    # 3) 실무 작성 사례 · 양식 집중 섹션
    ex_secs = sorted(
        ((sid, cnt["example:사례"] + cnt["example"]) for sid, cnt in blocks_by_sec.items() if (cnt["example:사례"] + cnt["example"]) > 0),
        key=lambda x: -x[1],
    )
    if ex_secs:
        routes.append({
            "situation": "표준 양식 · 실무 작성 사례를 바로 참조할 때",
            "targets": [sid for sid, _ in ex_secs[:6]],
            "hint": f"knowledge.filter_blocks(roles=['example', 'figure']) — 총 {sum(n for _, n in ex_secs)}개",
        })

    # 4) 표·산정 기준·평가표 집중 섹션
    tbl_secs = sorted(
        ((sid, cnt["table"]) for sid, cnt in blocks_by_sec.items() if cnt["table"] >= 2),
        key=lambda x: -x[1],
    )
    if tbl_secs:
        routes.append({
            "situation": "정량 표 · 기준표 · 요구사항 목록표를 확인할 때",
            "targets": [sid for sid, _ in tbl_secs[:6]],
            "hint": f"knowledge.assets(kind='table') — 총 {sum(n for _, n in tbl_secs)}개 표",
        })

    # 5) 상위 가로축 주제별 라우팅
    for ax in axes[:5]:
        routes.append({
            "situation": f"{ax['axis']} 관련 조항을 섹션 횡단으로 모을 때",
            "targets": ax.get("cardIds", [])[:6],
            "hint": ax.get("description", ""),
        })

    return routes


def _build_overview(build: DeckBuild, docs: list[SourceDoc], axes: list[dict[str, Any]]) -> str:
    """`# 이 자료는` 결정적 문서 전체 요약."""
    l1_nodes = [n for n in build.hierarchy if n.level == 1]
    total_pages = sum(len(d.page_starts) for d in docs if d.page_starts)
    role_counts = Counter(b.role for b in build.blocks)
    kp_cnt = sum(1 for b in build.blocks if b.role == "callout" and b.subrole == "KEYPOINT")
    warn_cnt = role_counts.get("warning", 0)

    parts_desc = ", ".join(n.title for n in l1_nodes[:6])
    if len(l1_nodes) > 6:
        parts_desc += f" 외 {len(l1_nodes) - 6}개 대분류"

    seg_by_id = {s.segment_id: s for s in build.segments}
    req_counts: Counter[str] = Counter()
    for c in build.cards:
        for rm in _REQ_CODE_RE.finditer(_card_text(c, seg_by_id)):
            req_counts[rm.group(1)] += 1

    sentences: list[str] = []
    if total_pages:
        sentences.append(
            f"총 {len(docs)}개 원본({total_pages}쪽)을 {len(build.sections)}개 섹션 · {len(build.cards)}개 카드 · "
            f"{len(build.blocks)}개 공간 블록(표 {role_counts.get('table', 0)}, 그림 {role_counts.get('figure', 0)}, "
            f"KEYPOINT {kp_cnt}, 유의사항 {warn_cnt})으로 구조화한 지식 덱이다."
        )
    else:
        sentences.append(
            f"총 {len(docs)}개 원본을 {len(build.sections)}개 섹션 · {len(build.cards)}개 카드 · "
            f"{len(build.blocks)}개 블록으로 구조화한 지식 덱이다."
        )
    if parts_desc:
        sentences.append(f"최상위 골격은 [{parts_desc}] 순으로 전개된다.")
    if req_counts:
        top_reqs = ", ".join(f"{k}({v})" for k, v in req_counts.most_common(8))
        sentences.append(f"문서 내 탐지된 요구사항 유형 코드: {top_reqs}.")
    elif axes:
        sentences.append(f"주요 교차 주제(가로축): {', '.join(a['axis'] for a in axes[:4])}.")
    return " ".join(sentences)


def synthesize_deck(
    build: DeckBuild,
    docs: list[SourceDoc],
    *,
    enricher: Optional[CardEnricher] = None,
    cache: Optional[EnrichmentCache] = None,
    language: str = "ko",
    tracer: Optional[PipelineTracer] = None,
    usage: Optional[dict[str, Any]] = None,
) -> DeckSynthesis:
    """결정적 전체 종합 + (선택) LLM 캐시 종합을 수행해 `build.synthesis` 와 카드 교차 링크를 채운다."""
    _build_section_judgments(build)
    cross_links_count = _build_cross_links(build)
    axes = _build_cross_cutting_axes(build)
    defects = _detect_defects_and_conflicts(build, docs)
    routes = _build_routing_guide(build, axes)
    overview = _build_overview(build, docs, axes)

    llm_upgraded = False
    if enricher is not None and build.sections:
        llm_upgraded = _try_llm_synthesis(
            build=build,
            overview_fallback=overview,
            axes=axes,
            defects=defects,
            routes=routes,
            enricher=enricher,
            cache=cache,
            language=language,
            usage=usage,
        )
        if llm_upgraded and build.synthesis.overview:
            overview = build.synthesis.overview

    synthesis = DeckSynthesis(
        overview=overview,
        cross_cutting_axes=axes,
        defects_and_conflicts=defects,
        routing_guide=routes,
    )
    build.synthesis = synthesis

    if tracer is not None:
        tracer.record("synthesize", "deck_synthesized", metrics={
            "crossLinks": cross_links_count,
            "crossCuttingAxes": len(axes),
            "defectsAndConflicts": len(defects),
            "routingEntries": len(routes),
            "llmUpgraded": llm_upgraded,
        })
    return synthesis


def _try_llm_synthesis(
    *,
    build: DeckBuild,
    overview_fallback: str,
    axes: list[dict[str, Any]],
    defects: list[dict[str, Any]],
    routes: list[dict[str, Any]],
    enricher: CardEnricher,
    cache: Optional[EnrichmentCache],
    language: str,
    usage: Optional[dict[str, Any]],
) -> bool:
    """`enriched` 빌드 시 LLM 으로 문서 전체 종합을 보강한다 (캐시 히트 시 0호출, 스키마 불일치 시 무오류 폴백)."""
    sec_digest = [
        {"sectionId": s.section_id, "title": s.title, "pages": s.pages, "cards": len(s.card_ids), "judgment": s.judgment[:140]}
        for s in build.sections[:40]
    ]
    digest_str = json.dumps(sec_digest, ensure_ascii=False)
    skey = hashlib.sha1(
        f"synth|{CARD_RULES_VERSION}|{getattr(enricher, 'model', 'default')}|{language}|{digest_str}".encode("utf-8")
    ).hexdigest()

    cached = cache.get(skey) if cache is not None else None
    if isinstance(cached, dict):
        if cached.get("_fallback"):
            return False
        if isinstance(cached.get("overview"), str):
            _apply_llm_synthesis(build, cached, axes, defects, routes)
            if usage is not None:
                usage["cacheHits"] = usage.get("cacheHits", 0) + 1
            return True

    prompt = "\n".join([
        "너는 문서 전체 종합 인덱서다. 아래 섹션 요약 목록만 보고 문서 전체 개요, 섹션 1줄 판단, 가로축 교차 주제, 결손·상충, 상황별 라우팅을 JSON으로 정리한다.",
        "도구는 쓰지 말고 JSON만 출력하라.",
        f"언어: {language}",
        "",
        "섹션 요약:",
        digest_str,
    ])
    try:
        data, meta = enricher.run(prompt, SYNTHESIS_SCHEMA)
    except Exception:
        # 테스트용 FakeEnricher 등이 카드 배치 JSON만 처리하는 경우 조용히 결정적 종합 유지
        if cache is not None:
            cache.put(skey, {"_fallback": True})
        return False

    if usage is not None and isinstance(meta, dict):
        usage["llmCalls"] = usage.get("llmCalls", 0) + int(meta.get("calls", 0) or 0)
        usage["inputTokens"] = usage.get("inputTokens", 0) + int(meta.get("inputTokens", 0) or 0)
        usage["outputTokens"] = usage.get("outputTokens", 0) + int(meta.get("outputTokens", 0) or 0)
        usage["totalTokens"] = usage.get("totalTokens", 0) + int(meta.get("totalTokens", 0) or 0)
        usage["llmSeconds"] = round(usage.get("llmSeconds", 0.0) + float(meta.get("seconds", 0.0) or 0.0), 2)

    if not isinstance(data, dict) or not isinstance(data.get("overview"), str) or not data["overview"].strip():
        if cache is not None:
            cache.put(skey, {"_fallback": True})
        return False

    if cache is not None:
        cache.put(skey, data)
    _apply_llm_synthesis(build, data, axes, defects, routes)
    return True


def _apply_llm_synthesis(
    build: DeckBuild,
    data: dict[str, Any],
    axes: list[dict[str, Any]],
    defects: list[dict[str, Any]],
    routes: list[dict[str, Any]],
) -> None:
    if isinstance(data.get("overview"), str) and data["overview"].strip():
        build.synthesis.overview = data["overview"].strip()
    sec_by_id = {s.section_id: s for s in build.sections}
    for item in data.get("sectionJudgments") or []:
        if isinstance(item, dict) and item.get("sectionId") in sec_by_id and isinstance(item.get("judgment"), str):
            sec_by_id[item["sectionId"]].judgment = item["judgment"].strip()
    existing_axis_names = {a["axis"] for a in axes}
    for ax in data.get("crossCuttingAxes") or []:
        if isinstance(ax, dict) and ax.get("axis") and ax["axis"] not in existing_axis_names:
            axes.append({
                "axis": str(ax["axis"]),
                "description": str(ax.get("description") or ""),
                "cardIds": [str(x) for x in (ax.get("cardIds") or [])],
                "pages": [int(x) for x in (ax.get("pages") or []) if isinstance(x, int)],
                "cardCount": len(ax.get("cardIds") or []),
            })
    for df in data.get("defectsAndConflicts") or []:
        if isinstance(df, dict) and df.get("note"):
            defects.append({
                "kind": str(df.get("kind") or "llm_note"),
                "severity": "medium",
                "note": str(df["note"]),
                "cardIds": [str(x) for x in (df.get("cardIds") or [])],
            })
    for rt in data.get("routingGuide") or []:
        if isinstance(rt, dict) and rt.get("situation"):
            routes.append({
                "situation": str(rt["situation"]),
                "targets": [str(x) for x in (rt.get("targets") or [])],
                "hint": str(rt.get("hint") or ""),
            })


def enrich_figure_summaries(
    build: DeckBuild,
    staging_dir: Path,
    *,
    enricher: Optional[CardEnricher] = None,
    cache: Optional[EnrichmentCache] = None,
    language: str = "ko",
    tracer: Optional[PipelineTracer] = None,
    max_vision_calls: int = 24,
    max_workers: int = 4,
    progress: Optional[Any] = None,
    cancel: Optional[Any] = None,
) -> dict[str, int]:
    """그림 자산에 결정적 주변 문맥 시각 요약 + (선택) 병렬 멀티모달 비전 요약을 채운다."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    blocks_by_page: dict[int, list[DocBlock]] = defaultdict(list)
    for b in build.blocks:
        if b.page is not None:
            blocks_by_page[b.page].append(b)
    card_by_id = {c.card_id: c for c in build.cards}

    det_filled = 0
    vision_filled = 0
    vision_cache_hits = 0
    vision_skipped_small = 0
    has_vision = enricher is not None and callable(getattr(enricher, "describe_figure", None))

    figures = [a for a in build.assets if a.kind == "figure"]
    vision_queue: list[tuple[Any, Path, str, str]] = []

    for asset in figures:
        pno = asset.anchor.page
        card = card_by_id.get(asset.card_id)
        siblings = blocks_by_page.get(pno, ()) if pno is not None else ()
        context_bits: list[str] = []
        if asset.caption:
            context_bits.append(f"캡션: {asset.caption}")
        for sb in siblings:
            if sb.role in ("example", "callout", "warning") and sb.text.strip():
                tag = sb.subrole or sb.role
                context_bits.append(f"[{tag}] {sb.text.strip()[:120]}")
                if len(context_bits) >= 4:
                    break
        if not context_bits and card is not None and card.summary:
            context_bits.append(card.summary[:160])

        if not asset.visual_summary and context_bits:
            asset.visual_summary = " / ".join(context_bits)[:320]
            det_filled += 1

        if not (has_vision and asset.crop_path):
            continue
        crop_file = staging_dir / asset.crop_path
        if not crop_file.is_file():
            continue

        # 작은 장식 아이콘/로고(폭·높이 110 미만 또는 면적 22,000 미만)는 비전 LLM 호출을 건너뛴다
        if asset.bbox is not None:
            bh = max(0, asset.bbox[2] - asset.bbox[0])
            bw = max(0, asset.bbox[3] - asset.bbox[1])
            if min(bw, bh) < 90 or (bw * bh) < 12000:
                vision_skipped_small += 1
                continue

        img_sha = hashlib.sha1(crop_file.read_bytes()).hexdigest()
        vkey = hashlib.sha1(
            f"figvision|{CARD_RULES_VERSION}|{getattr(enricher, 'model', 'default')}|{language}|{img_sha}".encode("utf-8")
        ).hexdigest()
        cached = cache.get(vkey) if cache is not None else None
        if isinstance(cached, dict) and isinstance(cached.get("visualSummary"), str):
            asset.visual_summary = cached["visualSummary"]
            vision_cache_hits += 1
            continue
        if len(vision_queue) < max_vision_calls:
            vision_queue.append((asset, crop_file, vkey, " | ".join(context_bits)))

    if vision_queue and has_vision:
        total_vis = len(vision_queue)
        done_vis = 0
        if callable(progress):
            progress("vision", 0.94, {"visionDone": 0, "visionTotal": total_vis})

        def _work(item: tuple[Any, Path, str, str]) -> tuple[Any, str, Optional[str]]:
            asset_obj, cfile, key, ctx = item
            if cancel is not None and cancel.is_set():
                return asset_obj, key, None
            vis_text, _ = enricher.describe_figure(cfile, asset_obj.caption, ctx)  # type: ignore[attr-defined]
            return asset_obj, key, (vis_text.strip()[:400] if isinstance(vis_text, str) and vis_text.strip() else None)

        with ThreadPoolExecutor(max_workers=max(1, min(max_workers, total_vis)), thread_name_prefix="kdeck-vision") as pool:
            futs = [pool.submit(_work, item) for item in vision_queue]
            for fut in as_completed(futs):
                done_vis += 1
                try:
                    asset_obj, key, summary = fut.result()
                    if summary:
                        asset_obj.visual_summary = summary
                        if cache is not None:
                            cache.put(key, {"visualSummary": summary})
                        vision_filled += 1
                except Exception as exc:
                    logger.warning("[knowledge] 그림 비전 요약 스킵: %s", exc)
                if callable(progress):
                    progress("vision", 0.94 + 0.04 * (done_vis / total_vis), {"visionDone": done_vis, "visionTotal": total_vis})

    stats = {
        "deterministicFilled": det_filled,
        "visionFilled": vision_filled,
        "visionCacheHits": vision_cache_hits,
        "visionSkippedSmall": vision_skipped_small,
    }
    if tracer is not None:
        tracer.record("vision", "figures_summarized", metrics=stats)
    return stats
