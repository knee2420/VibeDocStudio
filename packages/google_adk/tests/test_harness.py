"""vibe-google-adk Spec-Kit 계약 · 드라이버 · H01~H15 린트 · resource↔outline 연동 · SSE API 테스트."""
from __future__ import annotations

import json
from pathlib import Path

import fitz
import httpx
import pytest

from vibe_google_adk.contracts import OutlineScope, RunRequest, SessionStateStore
from vibe_google_adk.drivers.outline_ops import OutlineDriver
from vibe_google_adk.drivers.vault_ops import ResourceDriver, detect_full_read_intent
from vibe_google_adk.mcp_server.stdio_server import DomainMcpServer
from vibe_google_adk.server import create_app


def _build_fixture_vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    (vault / "decisions").mkdir(parents=True)
    (vault / "templates").mkdir(parents=True)
    (vault / "sources").mkdir(parents=True)

    (vault / "decisions" / "D01_보안정책.md").write_text(
        "---\n유형: 결정\n상태: 확정\n---\n# D01 보안 정책\n모든 테넌트 데이터는 AES-256 암호화를 의무 적용한다.\n",
        encoding="utf-8",
    )
    (vault / "decisions" / "D02_초안.md").write_text(
        "---\n유형: 결정\n상태: 검토 중\n---\n# D02 초안\n미확정 초안입니다.\n",
        encoding="utf-8",
    )
    (vault / "templates" / "!(Template) 결정카드.md").write_text(
        "---\n유형: 템플릿\n---\n# 템플릿\n",
        encoding="utf-8",
    )
    (vault / "회의록_1215.md").write_text(
        "---\n유형: 회의\n---\n# 12.15 회의록\n1차 출시는 2027-02-03 으로 최종 확정되었다.\n",
        encoding="utf-8",
    )
    (vault / "미열람_문서.md").write_text("# 미열람 문서\n읽지 않은 비밀 수치 999\n", encoding="utf-8")
    (vault / "sources" / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    # 실물 PDF 생성 (PyMuPDF)
    pdf = fitz.open()
    pg = pdf.new_page()
    pg.insert_text((72, 100), "RFP Security Requirement: Tenant AES-256 Encryption Mandatory.")
    pg.insert_text((72, 140), "Milestone Deadline: 2027-02-03 Launch Gate.")
    pdf.save(str(vault / "sources" / "제안요청서.pdf"))
    pdf.close()

    # 실물 .outline 생성
    outline_doc = {
        "title": "주요 일정",
        "nodes": [
            {
                "id": "PLN-01",
                "text": "[12.16] Document Engineering 세팅",
                "completed": False,
                "collapsed": False,
                "children": [
                    {
                        "id": "N-EXIST",
                        "text": "<<resource: decisions/D01_보안정책.md #L5-L5 | AES-256 암호화>>",
                        "completed": False,
                        "collapsed": False,
                        "children": [],
                    }
                ],
            },
            {"id": "PLN-02", "text": "후속 단계", "completed": False, "collapsed": False, "children": []},
        ],
    }
    (vault / "주요 일정.outline").write_text(json.dumps(outline_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return vault


def test_resource_driver_clusters_pdf_marks_and_intent(tmp_path: Path) -> None:
    vault = _build_fixture_vault(tmp_path)
    store = SessionStateStore(tmp_path / "state")
    sid = "sess-res"
    store.init_run(RunRequest(sessionId=sid, prompt="test", vaultRoot=str(vault)))
    drv = ResourceDriver(store, sid)

    # intents.ko 검증
    assert detect_full_read_intent("결정 카드들을 전부 비교해 줘") == (True, "카드")
    assert detect_full_read_intent("전체적으로 요약해 줘") == (False, None)

    # ws_overview & ws_collect (초안·서식 분리)
    ov = drv.ws_overview()
    assert ov.ok and "결정 카드" in ov.for_llm
    col = drv.ws_collect("결정 카드")
    assert col.data["primaryUnique"] == ["decisions/D01_보안정책.md"]
    assert "decisions/D02_초안.md" in col.data["drafts"]

    # ws_read_pdf with_boxes=True -> 0..1000 bbox 추출 + readPaths 기록
    pdf_out = drv.ws_read_pdf("sources/제안요청서.pdf", page=1, with_boxes=True)
    assert pdf_out.ok and "@bbox(" in pdf_out.for_llm
    assert "sources/제안요청서.pdf" in store.get_read_paths(sid)

    # res_mark_upsert -> userMarks 보존 + KernelEffect 2종 발행
    marks_file = vault / ".vibe" / "resource-marks.json"
    marks_file.parent.mkdir(parents=True, exist_ok=True)
    marks_file.write_text(
        json.dumps({"files": {"sources/제안요청서.pdf": {"path": "sources/제안요청서.pdf", "userMarks": [{"label": "내 마크"}], "aiMarkSets": {}}}}),
        encoding="utf-8",
    )
    mk = drv.res_mark_upsert(
        path="sources/제안요청서.pdf",
        markSetId="lens:보안필독",
        title="보안 필독",
        mode="replace_set",
        marks=[{"page": 1, "bbox": [100, 100, 150, 700], "label": "AES-256 필수", "tone": "warning"}],
    )
    assert mk.ok and len(mk.effects) == 2
    saved = json.loads(marks_file.read_text(encoding="utf-8"))
    assert saved["files"]["sources/제안요청서.pdf"]["userMarks"] == [{"label": "내 마크"}]
    assert "lens:보안필독" in saved["files"]["sources/제안요청서.pdf"]["aiMarkSets"]


def test_outline_lint_gates_and_resource_handoff_h15(tmp_path: Path) -> None:
    vault = _build_fixture_vault(tmp_path)
    store = SessionStateStore(tmp_path / "state")
    sid = "sess-combo"
    store.init_run(
        RunRequest(
            sessionId=sid,
            prompt="test",
            vaultRoot=str(vault),
            activePath="주요 일정.outline",
            outlineScope=OutlineScope(path="주요 일정.outline", allowedNodeIds=["PLN-01"], active=True),
        )
    )
    res_drv = ResourceDriver(store, sid)
    ol_drv = OutlineDriver(store, sid, enforce_reads=True)

    mp = ol_drv.ol_map("주요 일정.outline")
    bhash = mp.data["baseHash"]

    # H04: outlineScope 활성 중 ol_create 차단
    assert ol_drv.ol_create("새문서.outline", "새문서", [{"text": "a"}]).error_code == "olCreateBlockedByOutlineScope"
    # H02: 범위 밖 노드(PLN-02) 수정 차단
    assert ol_drv.ol_propose_patch("주요 일정.outline", bhash, [{"op": "replace", "targetId": "PLN-02", "text": "x"}]).error_code == "outOfScope"
    # H07: 멀티라인 불릿 차단
    assert ol_drv.ol_propose_patch("주요 일정.outline", bhash, [{"op": "insert_after", "targetId": "PLN-01", "inside": True, "items": [{"text": "a\nb"}]}]).error_code == "LINT_MULTILINE_BULLET"
    # H09: 기존 근거 태그 유실 차단
    assert ol_drv.ol_propose_patch("주요 일정.outline", bhash, [{"op": "replace", "targetId": "N-EXIST", "text": "근거 지움"}]).error_code == "LINT_RESOURCE_TAG_STRIPPED"
    # H14: 일반 이미지 텍스트 태그 차단
    assert ol_drv.ol_propose_patch("주요 일정.outline", bhash, [{"op": "insert_after", "targetId": "PLN-01", "inside": True, "items": [{"text": "<<resource: sources/chart.png | 그림>>"}]}]).error_code == "LINT_IMAGE_USE_OUTLINE_FILE"
    # H15: 미열람 문서 인용 차단
    assert ol_drv.ol_propose_patch("주요 일정.outline", bhash, [{"op": "insert_after", "targetId": "PLN-01", "inside": True, "items": [{"text": "<<resource: 미열람_문서.md #L2-L2 | 999>>"}]}]).error_code == "LINT_UNREAD_RESOURCE_SOURCE"

    # resource-agent 가 회의록을 열람 -> readPaths 공유 -> outline-agent H15 통과!
    res_drv.read_file("회의록_1215.md")
    staged = ol_drv.ol_propose_patch(
        "주요 일정.outline",
        bhash,
        [{"op": "insert_after", "targetId": "PLN-01", "inside": True, "items": [{"text": "<<resource: 회의록_1215.md #L5-L5 | 2027-02-03 확정>>"}]}],
        summary="회의록 확정일 근거 추가",
    )
    assert staged.ok and staged.effects[0].type == "proposal.staged"
    pid = staged.data["proposalId"]

    # 승인 전 원본 미변경 확인
    assert "2027-02-03 확정" not in (vault / "주요 일정.outline").read_text(encoding="utf-8")

    # 승인 반영 + Undo 복원 확인
    applied = ol_drv.apply_proposal(pid)
    assert applied.ok
    assert "2027-02-03 확정" in (vault / "주요 일정.outline").read_text(encoding="utf-8")

    undone = ol_drv.undo_batch(applied.data["batchId"])
    assert undone.ok
    assert "2027-02-03 확정" not in (vault / "주요 일정.outline").read_text(encoding="utf-8")


def test_mcp_domain_isolation_and_plan_mode(tmp_path: Path) -> None:
    vault = _build_fixture_vault(tmp_path)
    state_dir = tmp_path / "state"
    store = SessionStateStore(state_dir)
    store.init_run(RunRequest(sessionId="s1", prompt="p", vaultRoot=str(vault), permissionMode="plan"))
    res_mcp = DomainMcpServer("resource", str(state_dir), "s1")
    names = {s["name"] for s in res_mcp.tool_specs()}
    assert "ws_overview" in names
    assert "ol_propose_patch" not in names
    assert "res_mark_upsert" not in names  # plan 모드에서는 쓰기 도구 비노출


@pytest.mark.asyncio
async def test_fastapi_health_cards_and_queries(tmp_path: Path) -> None:
    app = create_app(state_dir=tmp_path / "srv")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r1 = await client.get("/health")
        assert r1.status_code == 200 and r1.json()["engine"] == "google-adk"
        assert r1.json()["transport"] == "agy-acp"
        r2 = await client.get("/.well-known/agent-card.json")
        assert r2.status_code == 200 and "skills" in r2.json()
        r3 = await client.get("/v3/test-queries")
        assert r3.status_code == 200 and len(r3.json()["queries"]) >= 8
