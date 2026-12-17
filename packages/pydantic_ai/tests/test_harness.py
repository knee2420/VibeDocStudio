"""vibe-pydantic-ai Spec-Kit 계약 · 드라이버 · H01~H15 린트 · resource↔outline 연동 · FastAPI SSE 테스트."""
from __future__ import annotations

import json
from pathlib import Path

import fitz
import httpx
import pytest

from vibe_pydantic_ai.contracts import OutlineScope, RunRequest, SessionStateStore
from vibe_pydantic_ai.drivers.outline_ops import OutlineDriver
from vibe_pydantic_ai.drivers.vault_ops import ResourceDriver, detect_full_read_intent
from vibe_pydantic_ai.mcp_server.stdio_server import DomainMcpServer
from vibe_pydantic_ai.server import create_app


def _build_fixture_vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    (vault / "decisions").mkdir(parents=True)
    (vault / "sources").mkdir(parents=True)
    (vault / "decisions" / "D01_보안정책.md").write_text(
        "---\n유형: 결정\n상태: 확정\n---\n# D01 보안 정책\nAES-256 암호화 필수.\n",
        encoding="utf-8",
    )
    (vault / "회의록_1215.md").write_text(
        "---\n유형: 회의\n---\n# 12.15 회의록\n1차 출시는 2027-02-03 최종 확정.\n",
        encoding="utf-8",
    )
    pdf = fitz.open()
    pg = pdf.new_page()
    pg.insert_text((72, 100), "Security Policy: AES-256 Required.")
    pdf.save(str(vault / "sources" / "제안요청서.pdf"))
    pdf.close()
    (vault / "주요 일정.outline").write_text(
        json.dumps(
            {
                "title": "주요 일정",
                "nodes": [
                    {"id": "PLN-01", "text": "[12.16] Document Engineering 세팅", "completed": False, "collapsed": False, "children": []},
                    {"id": "PLN-02", "text": "후속 단계", "completed": False, "collapsed": False, "children": []},
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return vault


def test_pydantic_drivers_and_h15_handoff(tmp_path: Path) -> None:
    vault = _build_fixture_vault(tmp_path)
    store = SessionStateStore(tmp_path / "state")
    sid = "sess-pyd"
    store.init_run(
        RunRequest(
            sessionId=sid,
            prompt="test",
            vaultRoot=str(vault),
            activePath="주요 일정.outline",
            outlineScope=OutlineScope(path="주요 일정.outline", allowedNodeIds=["PLN-01"], active=True),
        )
    )
    assert detect_full_read_intent("결정 카드들을 전부 확인해 줘")[0] is True
    res = ResourceDriver(store, sid)
    ol = OutlineDriver(store, sid, enforce_reads=True)

    bhash = ol.ol_map("주요 일정.outline").data["baseHash"]
    # 열람 전 H15 차단
    blocked = ol.ol_propose_patch(
        "주요 일정.outline",
        bhash,
        [{"op": "insert_after", "targetId": "PLN-01", "inside": True, "items": [{"text": "<<resource: 회의록_1215.md #L5-L5 | 확정>>"}]}],
    )
    assert blocked.error_code == "LINT_UNREAD_RESOURCE_SOURCE"

    # 열람 후 통과 + 승인 + Undo
    res.read_file("회의록_1215.md")
    ok = ol.ol_propose_patch(
        "주요 일정.outline",
        bhash,
        [{"op": "insert_after", "targetId": "PLN-01", "inside": True, "items": [{"text": "<<resource: 회의록_1215.md #L5-L5 | 2027-02-03 최종 확정>>"}]}],
    )
    assert ok.ok
    app_out = ol.apply_proposal(ok.data["proposalId"])
    assert app_out.ok
    assert "2027-02-03 최종 확정" in (vault / "주요 일정.outline").read_text(encoding="utf-8")
    assert ol.undo_batch(app_out.data["batchId"]).ok
    assert "2027-02-03 최종 확정" not in (vault / "주요 일정.outline").read_text(encoding="utf-8")


def test_mcp_domain_isolation(tmp_path: Path) -> None:
    vault = _build_fixture_vault(tmp_path)
    state_dir = tmp_path / "state"
    store = SessionStateStore(state_dir)
    store.init_run(RunRequest(sessionId="s1", prompt="p", vaultRoot=str(vault)))
    ol_mcp = DomainMcpServer("outline", str(state_dir), "s1")
    names = {s["name"] for s in ol_mcp.tool_specs()}
    assert "ol_propose_patch" in names
    assert "ws_overview" not in names


@pytest.mark.asyncio
async def test_fastapi_endpoints(tmp_path: Path) -> None:
    app = create_app(state_dir=tmp_path / "srv")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r1 = await client.get("/health")
        assert r1.status_code == 200 and r1.json()["engine"] == "pydantic-ai"
        assert r1.json()["transport"] == "agy-acp"
        r2 = await client.get("/a2a/outline-agent/.well-known/agent-card.json")
        assert r2.status_code == 200 and r2.json()["name"] == "outline-agent"
