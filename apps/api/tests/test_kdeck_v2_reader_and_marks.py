"""kdeck/2 M3 reader 도구(synthesis · locate · filter_blocks) + 영속 렌즈 마크 + PyMuPDF 검증 테스트."""
from __future__ import annotations

import json
from pathlib import Path

import pymupdf

from app.resource.index.pipeline import IndexSpec, run_index
from app.resource.index.pipeline.reader import DeckReader
from app.resource.index.use_cases.toolbox import KnowledgeToolbox
from app.vault.marks import load_mark_sets, save_mark_set, verify_pdf_marks


class _SimpleDeckFiles:
    def __init__(self, root: Path) -> None:
        self._root = root

    def deck_dir(self, deck_id: str) -> Path:
        return self._root / deck_id


def _make_sample_pdf(path: Path) -> None:
    doc = pymupdf.open()
    # p1: 표지 + 목차
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 100), "CONTENTS", fontsize=16)
    p1.insert_text((72, 140), "Chapter 1 Functional Sizing ..... 1", fontsize=11)
    p1.insert_text((72, 165), "Chapter 2 Security Rules ..... 2", fontsize=11)
    # p2: Chapter 1 (2-column KEYPOINT + main text + figure)
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((72, 85), "Chapter 1 Functional Sizing", fontsize=15)
    p2.insert_text((70, 220), "KEYPOINT", fontsize=10)
    p2.insert_text((70, 238), "Apply adjustment factors", fontsize=9)
    p2.insert_text((195, 140), "Function point estimation requires standard worksheets and cost tables.", fontsize=10.5)
    p2.insert_text((195, 165), "Additional labor outside function points is estimated separately.", fontsize=10.5)
    p2.insert_text((195, 210), "See Chapter 2 for security constraints.", fontsize=10.5)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 90), False)
    pix.set_rect(pix.irect, (60, 140, 210))
    p2.insert_image(pymupdf.Rect(200, 270, 420, 420), pixmap=pix)
    p2.insert_text((290, 815), "| 1 |", fontsize=9)
    # p3: Chapter 2
    p3 = doc.new_page(width=595, height=842)
    p3.insert_text((72, 85), "Chapter 2 Security Rules", fontsize=15)
    p3.insert_text((195, 140), "Encrypt sensitive personal data with AES-256 and TLS 1.3.", fontsize=10.5)
    p3.insert_text((195, 170), "Access control must log all privileged operations.", fontsize=10.5)
    p3.insert_text((70, 220), "KEYPOINT", fontsize=10)
    p3.insert_text((70, 238), "Mandatory AES-256 encryption", fontsize=9)
    p3.insert_text((290, 815), "| 2 |", fontsize=9)
    doc.save(str(path))
    doc.close()


def test_reader_synthesis_locate_and_filter_blocks_via_toolbox(tmp_path: Path):
    pdf_path = tmp_path / "guide.pdf"
    _make_sample_pdf(pdf_path)

    decks_root = tmp_path / "decks"
    run_index(
        IndexSpec(deck_id="deck_guide", title="실무 가이드", source_paths=[str(pdf_path)], depth="structural"),
        decks_root / "deck_guide",
    )

    tb = KnowledgeToolbox(_SimpleDeckFiles(decks_root), vault_sources=lambda _: ["docs/guide.pdf"])
    scope = ["deck_guide"]

    # 1) knowledge.synthesis
    syn = tb.run("knowledge.synthesis", {}, scope)
    assert syn["schema"] == "kdeck/2"
    assert syn["overview"]
    assert isinstance(syn["crossCuttingAxes"], list)

    # 2) knowledge.toc 에 hierarchy nodeId 포함
    toc = tb.run("knowledge.toc", {"maxLevel": 2}, scope)
    assert toc.get("hierarchy")
    ch_nodes = [n for n in toc["hierarchy"] if "Chapter" in n.get("title", "")]
    assert len(ch_nodes) >= 2

    # 3) knowledge.locate(page=2, bbox=...) 역매핑
    loc = tb.run("knowledge.locate", {"page": 2, "bbox": [220, 100, 340, 280]}, scope)
    assert loc["page"] == 2
    assert loc.get("vaultPath") == "docs/guide.pdf"
    assert loc["blocks"]
    assert loc["cards"]
    assert loc["assets"]

    # 4) knowledge.filter_blocks(nodeIds=[...], roles=["chapter_cover", "callout:KEYPOINT"])
    ch1_id = ch_nodes[0]["nodeId"]
    filt = tb.run(
        "knowledge.filter_blocks",
        {"nodeIds": [ch1_id], "roles": ["chapter_cover", "callout:KEYPOINT"]},
        scope,
    )
    assert filt["total"] >= 1
    roles = {b["role"] for b in filt["blocks"]}
    assert "chapter_cover" in roles or "callout" in roles
    assert all(b.get("bbox") for b in filt["blocks"])


def test_vault_marks_persistence_lenses_and_pymupdf_verify(tmp_path: Path):
    vault_root = tmp_path / "vault"
    vault_root.mkdir()
    pdf_path = vault_root / "guide.pdf"
    _make_sample_pdf(pdf_path)

    # 1) 기본 세트 + 이름 붙은 읽기 렌즈 2종 저장 & 격리 검증
    save_mark_set(
        vault_root,
        target_path="guide.pdf",
        mark_set_id="default",
        title="기본 마크",
        marks=[{"page": 2, "bbox": [150, 320, 210, 880], "label": "Function point", "quote": "Function point estimation", "tone": "evidence"}],
        mode="replace_set",
    )
    save_mark_set(
        vault_root,
        target_path="guide.pdf",
        mark_set_id="lens:ax-portal",
        title="AX 포털 필독 렌즈",
        marks=[
            {"page": 2, "bbox": [250, 110, 310, 300], "label": "KEYPOINT 보정계수", "quote": "Apply adjustment factors", "tone": "evidence", "group": "Ch.1"},
            {"page": 3, "bbox": [150, 320, 210, 880], "label": "AES-256 암호화", "quote": "Encrypt sensitive personal data", "tone": "warning", "group": "Ch.2"},
            # 의도적으로 틀린 문구(오정렬 감지 테스트)
            {"page": 3, "bbox": [750, 100, 820, 300], "label": "없는 텍스트", "quote": "Completely Unrelated Quantum Phrase", "tone": "question", "group": "Miss"},
        ],
        mode="replace_set",
    )

    loaded = load_mark_sets(vault_root, target_path="guide.pdf")
    ids = {s["markSetId"] for s in loaded["sets"]}
    assert ids == {"default", "lens:ax-portal"}
    assert (vault_root / ".vibe" / "resource-marks.json").is_file()
    assert (vault_root / ".vibe" / "marks.jsonl").is_file()

    # replace 모드가 lens:* 세트는 보존하는지 검증
    save_mark_set(vault_root, target_path="guide.pdf", mark_set_id="default", marks=[], mode="replace")
    after_replace = load_mark_sets(vault_root, target_path="guide.pdf")
    assert any(s["markSetId"] == "lens:ax-portal" for s in after_replace["sets"])

    # 2) PyMuPDF clip 원문 대조 + 헤드리스 오버레이 PNG 생성 검증
    lens = load_mark_sets(vault_root, target_path="guide.pdf", mark_set_id="lens:ax-portal")["sets"][0]
    ver = verify_pdf_marks(pdf_path, lens["marks"], preview_dir=vault_root / ".vibe" / "mark-previews")
    assert ver["totalMarks"] == 3
    assert ver["summary"]["match"] >= 2
    assert ver["summary"]["misaligned"] == 1
    assert len(ver["previews"]) == 2
    for prev in ver["previews"]:
        assert Path(prev["path"]).is_file()
        assert Path(prev["path"]).stat().st_size > 1000
