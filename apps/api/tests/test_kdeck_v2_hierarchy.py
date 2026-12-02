"""kdeck/2 M1 표준 계층 컴파일러 · 공간 bbox · Trace 테스트."""
from __future__ import annotations

import json
from pathlib import Path

import pymupdf

from app.resource.index.pipeline import IndexSpec, run_index
from app.resource.index.pipeline.hierarchy import (
    RawPdfLine,
    RawPdfPage,
    RawPdfTable,
    compile_pdf_document,
)


def _line(page: int, text: str, y0: int, x0: int, y1: int, x1: int, size: float = 10.5, bold: bool = False) -> RawPdfLine:
    return RawPdfLine(page=page, text=text, bbox=[y0, x0, y1, x1], size=size, bold=bold, font="NanumGothic")


def test_stage0_running_header_and_offset_detection():
    pages: list[RawPdfPage] = []
    for p in range(1, 13):
        lines = [
            _line(p, "공공 SW사업 실무가이드", 30, 80, 46, 400, size=7.8),
            _line(p, "PartⅠ. 개요", 30, 620, 46, 860, size=7.8) if p % 2 == 1 and p >= 3 else _line(p, "", 30, 0, 40, 10),
            _line(p, f"본문 단락입니다. 페이지 {p} 의 주요 기준과 수치를 설명합니다.", 160, 100, 185, 860, size=10.5),
            _line(p, f"| {p - 2} |", 955, 480, 975, 520, size=8.5) if p >= 3 else _line(p, "", 955, 0, 960, 10),
        ]
        pages.append(RawPdfPage(page=p, width_pt=595.0, height_pt=842.0, lines=[l for l in lines if l.text]))

    compiled = compile_pdf_document(1, "guide.pdf", pages, fallback_title="가이드")
    assert compiled.page_offset == 2
    assert compiled.metrics["stage0"]["headersStripped"] >= 10
    assert compiled.metrics["stage0"]["footersStripped"] >= 10
    assert "PartⅠ. 개요" not in compiled.text
    assert compiled.metrics["stage4"]["orphanBlocks"] == 0


def test_stage1_printed_toc_visual_row_merge_and_anchoring():
    pages: list[RawPdfPage] = []
    # p1: 표지
    pages.append(RawPdfPage(1, 595, 842, lines=[_line(1, "테스트 가이드", 220, 180, 260, 780, size=22, bold=True)]))
    # p2: 인쇄 목차 (같은 시각적 행에 Part/Chapter/제목/쪽번호 분리 배치)
    pages.append(RawPdfPage(2, 595, 842, lines=[
        _line(2, "CONTENTS AT A GUIDE", 80, 100, 105, 420, size=17, bold=True),
        _line(2, "Part Ⅰ", 140, 100, 165, 220, size=18, bold=True),
        _line(2, "개요 및 원칙", 148, 250, 166, 480, size=12, bold=True),
        _line(2, "Chapter 1", 200, 220, 218, 320, size=11, bold=True),
        _line(2, "기능 요구사항(SFR)", 202, 340, 220, 560, size=11),
        _line(2, "02", 202, 820, 220, 860, size=11),
        _line(2, "Chapter 2", 240, 220, 258, 320, size=11, bold=True),
        _line(2, "보안 요구사항(SER)", 242, 340, 260, 560, size=11),
        _line(2, "04", 242, 820, 260, 860, size=11),
        _line(2, "부록 1. 기능점수 산정 사례", 300, 200, 318, 600, size=11),
        _line(2, "06", 300, 820, 318, 860, size=11),
    ]))
    # p3..p8: 본문 (offset=+2 → printed 1=p3, 2=p4, 4=p6, 6=p8)
    body_specs = {
        3: ("Part Ⅰ 개요 및 원칙", "Part Ⅰ 시작 안내입니다."),
        4: ("Chapter 1 기능 요구사항(SFR)", "기능점수 기반 요구사항 상세화 절차를 다룹니다."),
        5: ("1.2 세부 기준", "간이법 산정 시 보정계수와 단가를 적용합니다."),
        6: ("Chapter 2 보안 요구사항(SER)", "개인정보 보호 및 암호화 요구사항입니다."),
        7: ("2.2 암호화 기준", "전송구간 TLS 및 저장구간 AES 암호화를 적용합니다."),
        8: ("부록 1. 기능점수 산정 사례", "실무 사례 표와 전환 내역입니다."),
    }
    for pno, (head, body) in body_specs.items():
        pages.append(RawPdfPage(pno, 595, 842, lines=[
            _line(pno, head, 100, 100, 128, 700, size=15, bold=True),
            _line(pno, body, 180, 100, 210, 850, size=10.5),
            _line(pno, f"| {pno - 2} |", 955, 470, 975, 530, size=8.5),
        ]))

    compiled = compile_pdf_document(1, "toc.pdf", pages, fallback_title="목차 테스트")
    assert compiled.page_offset == 2
    s1 = compiled.metrics["stage1"]
    assert s1["declaredSource"] == "printed_toc"
    assert s1["tocPages"] == [2]
    assert s1["declaredCoverage"] == 1.0

    declared_titles = [(n.level, n.title, n.page_start) for n in compiled.hierarchy if n.origin == "declared" and n.level > 0]
    assert any(lvl == 1 and "Part Ⅰ" in t and pg == 3 for lvl, t, pg in declared_titles)
    assert any(lvl == 2 and "Chapter 1" in t and pg == 4 for lvl, t, pg in declared_titles)
    assert any(lvl == 2 and "Chapter 2" in t and pg == 6 for lvl, t, pg in declared_titles)
    assert any(lvl == 1 and "부록 1" in t and pg == 8 for lvl, t, pg in declared_titles)


def test_stage2_sidebar_callout_warning_example_isolation_and_table_guard():
    # 2컬럼 페이지: 왼쪽 여백에 질문/KEYPOINT/ADVICE, 오른쪽 본문에 사례 + 유의사항 + 표
    tbl = RawPdfTable(page=1, bbox=[450, 120, 620, 860], rows=[["구분", "내용"], ["항목1", "세부설명"]], index_on_page=1)
    page1 = RawPdfPage(1, 595, 842, lines=[
        _line(1, "기능점수 산정 결과로 어떻게", 130, 120, 150, 260, size=11, bold=True),
        _line(1, "사업 대가를 산정 하나요?", 154, 120, 174, 260, size=11, bold=True),
        _line(1, "제안요청서에는 기능 요구사항 내용 작성표를 필수 반영합니다.", 130, 310, 155, 860, size=10.5),
        _line(1, "필요 시 기능 목록 리스트 및 기능점수 산정 내역을 첨부합니다.", 165, 310, 190, 860, size=10.5),
        _line(1, "<SW개발비 간이법 산정 표준양식 사례>", 260, 310, 285, 760, size=11, bold=True),
        _line(1, "기능점수 외 추가 인력이 필요하면 별도 산정합니다.", 295, 310, 320, 860, size=10.5),
        _line(1, "KEYPOINT", 300, 120, 320, 230, size=10, bold=True),
        _line(1, "기능점수에 보정계수 적용 후 사업 대가 산정", 324, 120, 360, 275, size=9.5),
        # 표 내부 왼쪽 셀 텍스트 — 사이드바 콜아웃으로 오분류되면 안 된다
        _line(1, "구분?", 480, 130, 505, 220, size=9.5),
        _line(1, "작성 시 유의 사항", 660, 310, 682, 500, size=11, bold=True),
        _line(1, "• 연관된 기능이 있을 경우 고유번호를 명시한다.", 690, 310, 715, 840, size=10.0),
    ], tables=[tbl])

    compiled = compile_pdf_document(1, "two_col.pdf", [page1], fallback_title="사이드바")
    roles = {(b.role, b.subrole): b for b in compiled.blocks}
    assert ("callout", "KEYPOINT") in roles
    assert ("callout", "sidebar_question") in roles
    assert ("warning", "유의사항") in roles
    assert ("example", "사례") in roles
    assert ("table", "") in roles
    # 표 내부 셀("구분?")은 콜아웃이 되지 않아야 한다
    callout_texts = [b.text for b in compiled.blocks if b.role == "callout"]
    assert not any("구분?" in t for t in callout_texts)


def test_stage3_synthetic_hierarchy_and_trace_artifacts(tmp_path: Path):
    # 헤딩이 전혀 없는 3,200자 평문 문서 → origin="synthetic" 가상 계층 주입 확인
    para = "공공 소프트웨어 사업 발주 시 요구사항을 명확하게 정의해야 하며 예산과 기간을 객관적으로 산정한다. " * 12
    flat_txt = "\n\n".join(f"주제 {i}: {para}" for i in range(1, 7))
    src = tmp_path / "flat_notes.txt"
    src.write_text(flat_txt, encoding="utf-8")

    out_dir = tmp_path / "deck"
    outcome = run_index(
        IndexSpec(deck_id="test_flat", title="평문 테스트", source_paths=[str(src)], depth="structural"),
        out_dir,
    )
    assert outcome.quality["passed"]
    hdata = json.loads((out_dir / "hierarchy.json").read_text("utf-8"))
    synth = [n for n in hdata["nodes"] if n["origin"] == "synthetic"]
    assert len(synth) >= 2
    # trace.jsonl 및 metrics.json 기록 검증
    assert (out_dir / "trace.jsonl").is_file()
    assert (out_dir / "metrics.json").is_file()
    assert (out_dir / "blocks.json").is_file()
    metrics = json.loads((out_dir / "metrics.json").read_text("utf-8"))
    assert "ingest" in metrics["stageMs"]
    assert "segment" in metrics["stageMs"]


def test_pdf_pipeline_spatial_bbox_and_figure_crop(tmp_path: Path):
    pdf_path = tmp_path / "sample.pdf"
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 90), "1. Overview", fontsize=16)
    p1.insert_text((72, 130), "This section describes the system architecture and spatial anchors in detail.", fontsize=11)
    # 100x80 컬러 이미지 삽입
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 90), False)
    pix.set_rect(pix.irect, (40, 120, 210))
    p1.insert_image(pymupdf.Rect(72, 180, 320, 360), pixmap=pix)
    doc.save(str(pdf_path))
    doc.close()

    out_dir = tmp_path / "pdf_deck"
    outcome = run_index(
        IndexSpec(deck_id="test_pdf", title="PDF 공간 테스트", source_paths=[str(pdf_path)], depth="structural"),
        out_dir,
    )
    assert outcome.manifest["schema"] == "kdeck/2"
    assert outcome.quality["gates"]["spatialBbox"]["pass"]
    assert outcome.quality["gates"]["orphanBlocks"]["pass"]
    blocks = json.loads((out_dir / "blocks.json").read_text("utf-8"))
    assert any(b["role"] == "figure" and b.get("bbox") for b in blocks)
    # 실제 크롭 PNG 생성 검증
    cropped = list((out_dir / "figures").glob("*.png"))
    assert len(cropped) >= 1
