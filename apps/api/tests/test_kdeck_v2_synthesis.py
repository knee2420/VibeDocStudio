"""kdeck/2 M2 pipeline_96 전체 종합(synthesis) · 교차 링크 · 비전 요약 · bboxGrounding 테스트."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pymupdf

from app.resource.index.pipeline import IndexSpec, run_index


class _MemoryCache:
    def __init__(self) -> None:
        self._store: dict[str, dict[str, Any]] = {}

    def get(self, key: str) -> dict[str, Any] | None:
        return self._store.get(key)

    def put(self, key: str, value: dict[str, Any]) -> None:
        self._store[key] = value


class _MockSynthesisAndVisionEnricher:
    model = "gemini-3.8-flash-mock"

    def __init__(self) -> None:
        self.card_calls = 0
        self.synth_calls = 0
        self.vision_calls = 0

    def run(self, prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        if "overview" in (schema.get("properties") or {}):
            self.synth_calls += 1
            return {
                "overview": "LLM 종합 개요: 기능점수와 보안 기준이 결합된 공공 발주 문서다.",
                "sectionJudgments": [],
                "crossCuttingAxes": [
                    {"axis": "LLM-보안 연계", "description": "LLM 서비스에 가명처리·보안을 적용", "cardIds": [], "pages": [1]},
                ],
                "defectsAndConflicts": [
                    {"kind": "llm_note", "note": "예외 인력 산정 기준 확인 필요", "cardIds": []},
                ],
                "routingGuide": [
                    {"situation": "보안·가명처리 확인 시", "targets": ["SEC-01"], "hint": "보안 섹션 확인"},
                ],
            }, {"calls": 1, "input_tokens": 120, "output_tokens": 80, "total_tokens": 200, "seconds": 0.1}

        self.card_calls += 1
        arr = json.loads(prompt[prompt.index("["):])
        return {
            "cards": [
                {
                    "segmentId": item["segmentId"],
                    "summary": f"요약: {item['heading']} 핵심 기준.",
                    "elements": [{"name": "Function point", "kind": "개념", "detail": "사업대가 산정 단위"}],
                    "keywords": ["function", "adjustment"],
                    "aliases": ["FP"],
                    "questions": ["기능점수 산정 방식은?"],
                }
                for item in arr
            ]
        }, {"calls": 1, "input_tokens": 100, "output_tokens": 50, "total_tokens": 150, "seconds": 0.1}

    def describe_figure(self, image_path: Path, caption: str, context: str) -> tuple[str | None, dict[str, Any]]:
        self.vision_calls += 1
        assert image_path.is_file()
        return f"시각 요약({image_path.name}): 간이법 사업대가 산정 엑셀 양식 2종.", {"calls": 1}


def test_deterministic_synthesis_detects_code_asymmetry_and_cross_links(tmp_path: Path):
    pad = "- **요구사항 상세화**: 공공 SW 발주 기준\n- **예산 검증**: 기능점수 및 보정계수 적용\n" + ("세부 산정 근거 및 검토 절차를 기술한다. " * 12)
    md = tmp_path / "rfp.md"
    md.write_text(
        "\n".join([
            "# 1. 사업 개요",
            "본 사업은 통합 포털 구축으로 기능점수 및 보정계수 기반 예산 산정을 따른다. 자세한 내용은 부록 1 참조.",
            pad,
            "",
            "# 2. 상세요구사항",
            "## ECR-003 기능요구 일반사항",
            "포털 UI 화면 설계와 LLM 서비스 연계 기능을 ECR-003 에 포함한다. 기능점수 외 추가적인 인력은 별도 산정한다.",
            pad,
            "",
            "## ECR-006 가명처리 및 보안",
            "개인정보 가명처리와 암호화, 접근통제를 준수하며 SER-001 보안 요구사항과 연계한다.",
            pad,
            "",
            "## SER-001 보안 요구사항",
            "전송구간 암호화 및 개인정보 접근통제 기준을 정의한다.",
            pad,
            "",
            "# 부록 1. 기능점수 산정 기준",
            "기능점수 산정 시 보정계수 5종(SW규모, 연계복잡성, 성능, 운영환경, 보안)을 적용한다.",
            pad,
        ]),
        encoding="utf-8",
    )
    out = tmp_path / "deck"
    res = run_index(IndexSpec(deck_id="syn_det", title="종합 테스트", source_paths=[str(md)], depth="structural"), out)
    assert res.quality["passed"]

    syn = json.loads((out / "synthesis.json").read_text("utf-8"))
    assert syn["overview"]
    assert len(syn["crossCuttingAxes"]) >= 1
    kinds = {d["kind"] for d in syn["defectsAndConflicts"]}
    # ECR 안에 기능/UI/LLM 이 있는데 SFR 이 없는 함정 + 예외/별도 산정 조항 모두 자동 탐지!
    assert "code_asymmetry" in kinds
    assert "exception_clause" in kinds
    assert len(syn["routingGuide"]) >= 1

    # index.md 에 pipeline_96 섹션들이 모두 렌더링되어야 한다
    idx_md = (out / "index.md").read_text("utf-8")
    assert "## 이 자료는" in idx_md
    assert "## 가로축 (교차 주제)" in idx_md
    assert "## ⚠️ 결손 · 상충 · 예외 주의" in idx_md
    assert "## 어디로 갈지 (상황별 라우팅)" in idx_md

    # 카드 간 교차 링크가 생성되어야 한다
    cards = json.loads((out / "cards.json").read_text("utf-8"))
    assert sum(len(c.get("crossLinks") or []) for c in cards) >= 1


def test_enriched_synthesis_vision_caching_and_bbox_grounding(tmp_path: Path):
    pdf_path = tmp_path / "guide.pdf"
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 80), "Chapter 1 Functional Sizing", fontsize=16)
    p1.insert_text((72, 120), "Function point estimation applies adjustment factors and unit price.", fontsize=11)
    p1.insert_text((72, 145), "Additional labor outside function points is estimated separately.", fontsize=11)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 140, 100), False)
    pix.set_rect(pix.irect, (80, 160, 220))
    p1.insert_image(pymupdf.Rect(72, 200, 340, 380), pixmap=pix)
    doc.save(str(pdf_path))
    doc.close()

    cache = _MemoryCache()
    enricher = _MockSynthesisAndVisionEnricher()
    out = tmp_path / "deck_enriched"

    res1 = run_index(
        IndexSpec(deck_id="syn_enr", title="보강 종합", source_paths=[str(pdf_path)], depth="enriched"),
        out,
        enricher=enricher,
        cache=cache,
    )
    assert res1.quality["passed"]
    assert res1.quality["gates"]["bboxGrounding"]["pass"]
    assert enricher.card_calls >= 1
    assert enricher.synth_calls == 1
    assert enricher.vision_calls == 1

    assets = json.loads((out / "assets.json").read_text("utf-8"))
    figs = [a for a in assets if a["kind"] == "figure"]
    assert figs and "엑셀 양식 2종" in figs[0].get("visualSummary", "")

    syn = json.loads((out / "synthesis.json").read_text("utf-8"))
    assert syn["overview"].startswith("LLM 종합 개요")

    # 2회차 실행: 카드 · 종합 · 비전 모두 캐시 히트로 LLM 호출 0회 증가!
    calls_before = (enricher.card_calls, enricher.synth_calls, enricher.vision_calls)
    run_index(
        IndexSpec(deck_id="syn_enr", title="보강 종합", source_paths=[str(pdf_path)], depth="enriched"),
        out,
        enricher=enricher,
        cache=cache,
    )
    assert (enricher.card_calls, enricher.synth_calls, enricher.vision_calls) == calls_before


def test_partial_json_recovery_and_stage_detail_roundtrip():
    from app.llm.adapters.agy_print import parse_json_text, recover_partial_json_objects
    from app.resource.index.models import KnowledgeDeck

    truncated = (
        '{"cards": ['
        '{"segmentId": "seg_001", "title": "1장 개요", "summary": "요약1", "elements": [{"name": "핵심", "detail": "내용"}]}, '
        '{"segmentId": "seg_002", "title": "2장 요구사항", "summary": "요약2", "elements": []}, '
        '{"segmentId": "seg_003", "title": "3장 잘린 카드", "summary": "잘림'
    )
    recovered = recover_partial_json_objects(truncated, required_key="segmentId")
    assert [c["segmentId"] for c in recovered] == ["seg_001", "seg_002"]

    # parse_json_text 가 잘린 cards JSON 도 자동으로 구출해야 한다
    parsed = parse_json_text(truncated)
    assert isinstance(parsed, dict)
    assert [c["segmentId"] for c in parsed["cards"]] == ["seg_001", "seg_002"]

    deck = KnowledgeDeck(
        id="dk_live",
        project_id="p1",
        title="테스트 덱",
        status="indexing",
        progress=55,
        stage="enrich",
        stage_detail={"batches": 16, "done": 9, "cards": 36, "segments": 62, "elapsedSeconds": 42.3},
    )
    d = deck.to_dict()
    assert d["stageDetail"]["done"] == 9
    restored = KnowledgeDeck.from_dict(d)
    assert restored.stage_detail["cards"] == 36
    assert restored.stage_detail["elapsedSeconds"] == 42.3

    # 완료 시 stage_detail 이 비어 있으면 직렬화에서 생략된다
    deck.stage_detail = {}
    assert "stageDetail" not in deck.to_dict()


def test_resolve_model_and_effort_avoids_agy_cli_conflict():
    from app.llm.adapters.agy_print import resolve_model_and_effort

    assert resolve_model_and_effort("gemini-4-hydrogen-medium", "low") == ("gemini-4-hydrogen-low", None)
    assert resolve_model_and_effort("gemini-3.8-flash-high", "low") == ("gemini-3.8-flash-low", None)
    assert resolve_model_and_effort("gpt-oss-120b-medium", "low") == ("gpt-oss-120b-medium", None)
    assert resolve_model_and_effort("gemini-4-hydrogen", "low") == ("gemini-4-hydrogen", "low")
    assert resolve_model_and_effort("gemini-4-hydrogen-medium", None) == ("gemini-4-hydrogen-medium", None)
