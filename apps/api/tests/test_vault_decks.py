"""볼트 지식 덱 — 덱은 분석을 요청한 디렉토리 안의 `<이름>.kdeck/` 폴더다 (docs/specs/deep-coread-testcases.md §A).

오프라인: LLM 보강 없이 구조 색인만 돈다.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import pytest

from app.assistant.workspace.service import ResourceWorkspace
from app.resource.index.adapters import (
    FileEnrichmentCache,
    FsDeckFiles,
    LocalDeckRegistry,
    LocalJobStore,
    VaultDeckFiles,
    VaultMirroringRegistry,
)
from app.resource.index.use_cases import (
    IndexJobRunner,
    KnowledgeToolbox,
    VaultDeckService,
)
from vibefs.workbench import Workbench

VAULT_ID = "vt1"


def _pdf(path: Path, pages: list[list[str]]) -> None:
    import fitz

    doc = fitz.open()
    for lines in pages:
        page = doc.new_page()
        y = 72
        for line in lines:
            page.insert_text((72, y), line, fontname="korea", fontsize=11)
            y += 20
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)


@pytest.fixture()
def env(tmp_path: Path):
    vault = tmp_path / "vault"
    _pdf(vault / "사업" / "RFP.pdf", [
        ["1. 사업 개요", "본 사업은 통합 포털을 구축한다."],
        ["2. 제출 서류", "사업수행계획서는 계약일로부터 14일 이내에 제출한다.", "착수계는 10일 이내 제출."],
    ])
    (vault / "사업" / "메모.md").write_text("# 메모\n\n착수 보고 일정 확인 필요.\n", encoding="utf-8")
    roots = {VAULT_ID: str(vault)}
    server = tmp_path / "server"
    listing = LocalDeckRegistry(server / "decks")
    files = VaultDeckFiles(FsDeckFiles(server / "decks"), listing, lambda vid: roots.get(vid))
    registry = VaultMirroringRegistry(listing, files)
    jobs = IndexJobRunner(registry=registry, files=files, jobs=LocalJobStore(server / "jobs"),
                          cache=FileEnrichmentCache(server / "cache"), enricher_factory=lambda: None)
    service = VaultDeckService(registry, files, jobs)
    yield {"vault": vault, "service": service, "jobs": jobs, "files": files, "registry": registry, "roots": roots}
    jobs.shutdown()


def _wait(jobs: IndexJobRunner, job_id: str) -> str:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        job = jobs.get(job_id)
        if job and job.terminal:
            return job.status
        time.sleep(0.05)
    raise AssertionError("색인이 끝나지 않았습니다")


def _link(vault: Path, rel: str) -> dict:
    return json.loads((vault / rel / "kdeck.json").read_text(encoding="utf-8"))


def test_promote_creates_kdeck_folder_next_to_the_source(env) -> None:
    vault, service, jobs = env["vault"], env["service"], env["jobs"]
    deck, job = service.promote(VAULT_ID, ["사업/RFP.pdf"])
    assert deck.vault_dir == "사업/RFP.kdeck"
    assert _wait(jobs, job.job_id) == "succeeded"
    # 덱 폴더 = 연결 정보 + 색인 결과. 원본은 그대로.
    assert (vault / "사업/RFP.kdeck/build/deck.json").exists()
    assert (vault / "사업/RFP.pdf").exists()
    link = _link(vault, "사업/RFP.kdeck")
    assert link["id"] == deck.id and link["sources"] == ["RFP.pdf"] and link["enabled"] is True
    assert link["status"] == "ready"
    assert not any(p.name.endswith(".building") for p in (vault / "사업" / "RFP.kdeck").iterdir())

    listed = service.scan(VAULT_ID)
    assert [d["vaultDir"] for d in listed] == ["사업/RFP.kdeck"]
    row = listed[0]
    assert row["usable"] and not row["stale"] and not row["missingSource"]
    assert row["sourceVaultPaths"] == ["사업/RFP.pdf"]


def test_knowledge_tools_read_the_vault_deck(env) -> None:
    service, jobs, files = env["service"], env["jobs"], env["files"]
    deck, job = service.promote(VAULT_ID, ["사업/RFP.pdf"])
    _wait(jobs, job.job_id)
    toolbox = KnowledgeToolbox(files, vault_sources=lambda _id: ["사업/RFP.pdf"])
    hits = toolbox.run("knowledge.grep", {"pattern": "착수계"}, [deck.id])
    # 맞은 줄의 실제 PDF 쪽과 볼트 경로가 따라온다 → ws_read_pdf(path, page, with_boxes) · resource.mark 로 바로 잇는다
    result = hits["results"][0]
    assert result["vaultPath"] == "사업/RFP.pdf"
    assert result["lines"][0]["page"] == 2 and "착수계" in result["lines"][0]["text"]
    loc = toolbox.suggest_evidence([deck.id], "착수계 제출 기한")
    assert loc and loc[0]["vaultPath"] == "사업/RFP.pdf" and loc[0].get("page") == 1


def test_enabled_toggle_is_written_to_the_vault_link(env) -> None:
    vault, service, jobs = env["vault"], env["service"], env["jobs"]
    deck, job = service.promote(VAULT_ID, ["사업/RFP.pdf"])
    _wait(jobs, job.job_id)
    service.set_enabled(VAULT_ID, deck.id, False)
    assert _link(vault, "사업/RFP.kdeck")["enabled"] is False
    assert service.scan(VAULT_ID)[0]["isChecked"] is False
    # 사람이 kdeck.json 을 직접 고쳐도 볼트 쪽이 정본
    link = _link(vault, "사업/RFP.kdeck")
    link["enabled"] = True
    (vault / "사업/RFP.kdeck/kdeck.json").write_text(json.dumps(link, ensure_ascii=False), encoding="utf-8")
    assert service.scan(VAULT_ID)[0]["isChecked"] is True


def test_moving_source_and_deck_together_keeps_the_link(env) -> None:
    vault, service, jobs, files = env["vault"], env["service"], env["jobs"], env["files"]
    deck, job = service.promote(VAULT_ID, ["사업/RFP.pdf"])
    _wait(jobs, job.job_id)
    shutil.move(str(vault / "사업"), str(vault / "2026_입찰"))
    listed = service.scan(VAULT_ID)
    assert listed[0]["vaultDir"] == "2026_입찰/RFP.kdeck"
    assert listed[0]["sourceVaultPaths"] == ["2026_입찰/RFP.pdf"]
    assert listed[0]["usable"] and not listed[0]["missingSource"]
    assert KnowledgeToolbox(files).run("knowledge.toc", {}, [deck.id])["toc"]


def test_changed_or_missing_source_is_reported(env) -> None:
    vault, service, jobs = env["vault"], env["service"], env["jobs"]
    deck, job = service.promote(VAULT_ID, ["사업/RFP.pdf"])
    _wait(jobs, job.job_id)
    pdf = vault / "사업/RFP.pdf"
    _pdf(pdf, [["1. 사업 개요", "변경된 원본"]])
    os.utime(pdf, ns=(time.time_ns(), time.time_ns() + 5_000_000_000))
    assert service.scan(VAULT_ID)[0]["stale"] is True
    # 재색인하면 다시 최신
    _, job2 = service.reindex(VAULT_ID, deck.id)
    assert _wait(jobs, job2.job_id) == "succeeded"
    assert service.scan(VAULT_ID)[0]["stale"] is False
    pdf.unlink()
    row = service.scan(VAULT_ID)[0]
    assert row["missingSource"] is True and row["usable"] is True  # 덱은 남는다 (정리는 사용자가)


def test_deleting_the_deck_removes_only_the_kdeck_folder(env) -> None:
    vault, service, jobs = env["vault"], env["service"], env["jobs"]
    deck, job = service.promote(VAULT_ID, ["사업/RFP.pdf"])
    _wait(jobs, job.job_id)
    service.delete(VAULT_ID, deck.id)
    assert not (vault / "사업/RFP.kdeck").exists()
    assert (vault / "사업/RFP.pdf").exists()
    assert service.scan(VAULT_ID) == []


def test_deleting_the_folder_in_the_explorer_drops_the_deck(env) -> None:
    vault, service, jobs = env["vault"], env["service"], env["jobs"]
    _, job = service.promote(VAULT_ID, ["사업/RFP.pdf"])
    _wait(jobs, job.job_id)
    shutil.rmtree(vault / "사업/RFP.kdeck")
    assert service.scan(VAULT_ID) == []


def test_folder_promote_puts_the_deck_inside_and_does_not_index_itself(env) -> None:
    vault, service, jobs = env["vault"], env["service"], env["jobs"]
    deck, job = service.promote(VAULT_ID, ["사업"])
    assert deck.vault_dir == "사업/사업.kdeck"
    assert _wait(jobs, job.job_id) == "succeeded"
    manifest = json.loads((vault / "사업/사업.kdeck/build/deck.json").read_text(encoding="utf-8"))
    assert not any(".kdeck" in s["path"] for s in manifest["sources"])
    # 다시 만들면 새 덱이 아니라 재색인
    again, job2 = service.promote(VAULT_ID, ["사업"])
    assert again.id == deck.id
    _wait(jobs, job2.job_id)
    assert len(service.scan(VAULT_ID)) == 1


def test_promote_rejects_paths_outside_the_vault(env) -> None:
    service = env["service"]
    with pytest.raises(ValueError):
        service.promote(VAULT_ID, ["../밖.pdf"])
    with pytest.raises(ValueError):
        service.promote(VAULT_ID, ["사업/없음.pdf"])


# --- 눈높이 동기화: 지금 보고 있는 화면 · 마크가 작업대에 남는다 ---------------------------------


def test_workbench_keeps_active_viewer_and_marks(tmp_path: Path) -> None:
    ws = ResourceWorkspace(state_dir=tmp_path / "state", sandbox_dir=tmp_path / "sandbox", agy_executable="agy")
    payload = {
        "projectId": "p",
        "activeResourceViewer": {"path": "사업/RFP.pdf", "kind": "pdf", "activePage": 21, "totalPages": 48},
        "resourceMarks": [
            {"id": "m1", "author": "user", "index": 1, "page": 21, "bbox": [100, 50, 180.4, 950], "label": "내 표시",
             "quoteText": "착수계는 10일 이내 제출."},
            {"id": "m2", "author": "ai", "index": 2, "page": 22, "bbox": None, "label": "근거"},
        ],
    }
    wb = ws.set_workbench("s1", json.dumps(payload, ensure_ascii=False))
    assert wb is not None
    state = ws.store.workbench_for("s1")
    assert state["activeResourceViewer"]["activePage"] == 21
    assert state["resourceMarks"][0]["bbox"] == [100, 50, 180, 950]
    text = Workbench.from_state(state).overview()
    assert "사업/RFP.pdf" in text and "p.21/48" in text
    assert "마크 1 [사용자] 내 표시" in text and "착수계는 10일" in text
    assert "마크 2 [AI]" in text


def test_image_heavy_pdf_is_capped_by_text_not_file_size(tmp_path: Path) -> None:
    """그림이 많은 PDF 는 파일이 커도 본문은 작다 — 상한은 뽑아낸 본문에 건다 (실험 자료 8.8MB 가이드에서 발견)."""
    import fitz

    from app.resource.index.pipeline import ScopeProfile
    from app.resource.index.pipeline.ingest import ingest_sources

    pdf = tmp_path / "heavy.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "1. 개요 — 그림이 많은 문서", fontname="korea", fontsize=11)
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 400, 400), 0)
    pix.set_rect(pix.irect, (120, 30, 200))
    page.insert_image(fitz.Rect(72, 100, 400, 400), pixmap=pix)
    doc.save(pdf, deflate=False)
    size = pdf.stat().st_size
    cap = max(4096, size // 4)
    report = ingest_sources([str(pdf)], ScopeProfile(max_file_bytes=cap))
    assert size > cap and [d.rel_path for d in report.docs] == ["heavy.pdf"], report.skipped
    # 텍스트 파일은 예전처럼 파일 크기로 자른다
    big = tmp_path / "big.md"
    big.write_text("# 큰 글\n\n" + "가" * (cap + 10), encoding="utf-8")
    assert any(s["path"] == "big.md" for s in ingest_sources([str(big)], ScopeProfile(max_file_bytes=cap)).skipped)
