"""vibe-pydantic-ai FastAPI SSE 서버 (기본 포트: 8102, 100% agy ACP + pydantic-graph 구동)."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncGenerator

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from .a2a_cards import build_agent_cards
from .acp_runtime import AcpPool
from .agents.pydantic_graph_orchestrator import run_pydantic_orchestration
from .contracts import KernelEffect, ProposalDecisionRequest, RunRequest, SessionStateStore
from .drivers.outline_ops import OutlineDriver


class VaultFileSaveRequest(BaseModel):
    vaultRoot: str
    path: str
    content: str

TEST_QUERY_PRESETS: list[dict[str, Any]] = [
    {"id": "RES-01", "category": "resource", "label": "볼트 지도 · 군집 탐색", "prompt": "현재 마운트된 볼트의 전체 자료 지도(ws_overview)를 보고 주요 군집과 파일 구성을 요약해 줘.", "forceRoute": "resource"},
    {"id": "RES-02", "category": "resource", "label": "결정 카드 전수 조사 (커버리지)", "prompt": "볼트 안의 결정 카드들을 빠짐없이 전수 확인해서 초안·서식을 제외하고 확정된 핵심 결정과 수치를 출처와 함께 정리해 줘.", "forceRoute": "resource"},
    {"id": "RES-03", "category": "resource", "label": "PDF 정밀 읽기 + 비파괴 마킹", "prompt": "마운트된 PDF 파일의 핵심 요구사항과 주의 조항을 ws_read_pdf(with_boxes=true)로 확인하고 res_mark_upsert 로 화면에 마킹해 줘.", "forceRoute": "resource"},
    {"id": "OL-01", "category": "outline", "label": "아웃라인 압축 지도 조회", "prompt": "열려 있는 .outline 파일의 전체 계층 구조를 ol_map 으로 압축 파악해 핵심 마일스톤을 요약해 줘.", "forceRoute": "outline"},
    {"id": "OL-02", "category": "outline", "label": "아웃라인 Staged 트리 패치", "prompt": "열려 있는 .outline 의 첫 번째 루트 항목 하위에 '검증 체크포인트' 하위 항목 2개를 ol_propose_patch 로 Staged 제안해 줘.", "forceRoute": "outline"},
    {"id": "OL-03", "category": "outline", "label": "선택 범위 잠금(outlineScope) 검증", "prompt": "선택된 아웃라인 불릿 하위에만 실행 세부 항목 1개를 추가해 줘. 다른 파일이나 새 .outline 은 만들지 마.", "forceRoute": "outline"},
    {"id": "COMBO-01", "category": "outline+resource", "label": "자료 조사 → 아웃라인 근거 반영 (H15 연동)", "prompt": "볼트의 회의록과 결정 카드를 직접 읽어 핵심 확정 사항을 뽑아낸 뒤, 열려 있는 .outline 의 첫 번째 항목 하위에 <<resource: ...>> 근거 태그와 함께 Staged 패치로 정리해 줘.", "forceRoute": "resource_to_outline"},
    {"id": "COMBO-02", "category": "outline+resource", "label": "PDF 근거 마킹 + 아웃라인 반영", "prompt": "마운트된 PDF 에서 보안·일정 핵심 문장을 찾아 화면에 마킹(res_mark_upsert)하고, 동일한 근거를 <<resource: 파일.pdf #pN | 발췌>> 형태로 열려 있는 .outline 하위에 Staged 제안해 줘.", "forceRoute": "resource_to_outline"},
]


def create_app(state_dir: Path | None = None, base_url: str = "http://127.0.0.1:8102") -> FastAPI:
    root_state = state_dir or Path(os.environ.get("VIBE_PYDANTIC_STATE_DIR") or Path(tempfile.gettempdir()) / "vibe_pydantic_ai_state")
    sandbox_dir = root_state / "sandbox"
    store = SessionStateStore(root_state / "sessions")
    pool = AcpPool(sandbox_dir=sandbox_dir, executable=os.environ.get("AGY_EXECUTABLE", "agy"))
    active_cancels: dict[str, asyncio.Event] = {}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        pool.close()

    app = FastAPI(title="Vibe Pydantic AI Kernel Server (ACP + pydantic-graph)", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.store = store
    app.state.pool = pool

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "engine": "pydantic-ai",
            "transport": "agy-acp",
            "version": "0.1.0",
            "mcpServers": ["vibe-resource", "vibe-outline", "vibe-kdeck"],
            "agents": ["lead-orchestrator", "resource-agent", "outline-agent"],
        }

    @app.get("/.well-known/agent-card.json")
    def lead_card() -> dict[str, Any]:
        return build_agent_cards(base_url, "pydantic-ai")["lead"]

    @app.get("/a2a/{agent_id}/.well-known/agent-card.json")
    def subagent_card(agent_id: str) -> dict[str, Any]:
        cards = build_agent_cards(base_url, "pydantic-ai")
        if agent_id not in cards:
            raise HTTPException(status_code=404, detail=f"Unknown agent: {agent_id}")
        return cards[agent_id]

    @app.get("/v3/test-queries")
    def test_queries() -> dict[str, Any]:
        return {"engine": "pydantic-ai", "queries": TEST_QUERY_PRESETS}

    @app.post("/v3/vault/ensure-demo")
    def ensure_demo_vault(reset: bool = False) -> dict[str, Any]:
        import fitz

        demo = root_state / "demo_vault"
        (demo / "decisions").mkdir(parents=True, exist_ok=True)
        (demo / "templates").mkdir(parents=True, exist_ok=True)
        (demo / "sources").mkdir(parents=True, exist_ok=True)
        if reset or not (demo / "decisions" / "D01_보안정책.md").exists():
            (demo / "decisions" / "D01_보안정책.md").write_text(
                "---\n유형: 결정\n상태: 확정\n---\n# D01 보안 정책\n모든 테넌트 데이터는 AES-256 암호화를 의무 적용한다.\n",
                encoding="utf-8",
            )
            (demo / "decisions" / "D02_초안.md").write_text(
                "---\n유형: 결정\n상태: 검토 중\n---\n# D02 초안\n미확정 초안입니다.\n",
                encoding="utf-8",
            )
            (demo / "templates" / "!(Template) 결정카드.md").write_text("---\n유형: 템플릿\n---\n# 템플릿\n", encoding="utf-8")
            (demo / "회의록_1215.md").write_text(
                "---\n유형: 회의\n---\n# 12.15 회의록\n1차 출시는 2027-02-03 으로 최종 확정되었으며 보안 기준은 AES-256이다.\n",
                encoding="utf-8",
            )
            pdf = fitz.open()
            pg = pdf.new_page()
            pg.insert_text((72, 100), "RFP Security: Tenant AES-256 Encryption Mandatory.")
            pg.insert_text((72, 140), "Launch Milestone: 2027-02-03 Target Gate.")
            pdf.save(str(demo / "sources" / "제안요청서.pdf"))
            pdf.close()
            (demo / "주요 일정.outline").write_text(
                json.dumps(
                    {
                        "version": "1.0.0",
                        "id": "demo-schedule",
                        "title": "주요 일정",
                        "defaultView": "bullets",
                        "rootNodes": [
                            {"id": "PLN-01", "text": "[12.16] Document Engineering 세팅", "isFolded": False, "children": []},
                            {"id": "PLN-02", "text": "후속 단계", "isFolded": False, "children": []},
                        ],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            mf = demo / ".vibe" / "resource-marks.json"
            if reset and mf.exists():
                mf.unlink()
        return {"vaultRoot": str(demo.resolve()), "defaultOutline": "주요 일정.outline", "defaultPdf": "sources/제안요청서.pdf"}

    @app.put("/v3/vault/file")
    def save_vault_file(body: VaultFileSaveRequest) -> dict[str, Any]:
        root = Path(body.vaultRoot.strip().strip('"').strip("'")).resolve()
        if not root.is_dir():
            raise HTTPException(status_code=404, detail="Vault root not found")
        target = (root / body.path).resolve()
        if target != root and root not in target.parents:
            raise HTTPException(status_code=403, detail="MOUNT_DENIED")
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(body.content, encoding="utf-8")
        os.replace(tmp, target)
        return {"ok": True, "path": target.relative_to(root).as_posix()}

    @app.get("/v3/vault/raw")
    def vault_raw_file(vaultRoot: str, path: str) -> FileResponse:
        root = Path(vaultRoot.strip().strip('"').strip("'")).resolve()
        target = (root / path).resolve()
        if target != root and root not in target.parents:
            raise HTTPException(status_code=403, detail="MOUNT_DENIED")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        return FileResponse(path=str(target), filename=target.name)

    @app.get("/v3/vault/tree")
    def vault_tree(vaultRoot: str) -> dict[str, Any]:
        target_p = Path(vaultRoot.strip().strip('"').strip("'")).resolve()
        initial_file: str | None = None
        if target_p.is_file():
            root = target_p.parent
            initial_file = target_p.name
        elif target_p.is_dir():
            root = target_p
        else:
            raise HTTPException(status_code=404, detail=f"경로를 찾을 수 없습니다: {vaultRoot}")
        skip = {".git", ".vibe", "node_modules", "__pycache__", ".venv", ".obsidian"}
        files: list[dict[str, Any]] = []
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in sorted(dns) if d not in skip]
            for fn in sorted(fns):
                p = Path(dp) / fn
                files.append({"path": p.relative_to(root).as_posix(), "ext": p.suffix.lower(), "size": p.stat().st_size})
        return {"vaultRoot": str(root), "initialFile": initial_file, "files": files[:600]}

    @app.get("/v3/vault/file")
    def vault_file(vaultRoot: str, path: str) -> dict[str, Any]:
        import fitz

        root = Path(vaultRoot.strip().strip('"').strip("'")).resolve()
        target = (root / path).resolve()
        if target != root and root not in target.parents:
            raise HTTPException(status_code=403, detail="MOUNT_DENIED")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        ext = target.suffix.lower()
        marks_doc: dict[str, Any] = {}
        mf = root / ".vibe" / "resource-marks.json"
        if mf.exists():
            try:
                all_m = json.loads(mf.read_text(encoding="utf-8"))
                marks_doc = (all_m.get("files") or {}).get(target.relative_to(root).as_posix(), {})
            except Exception:
                pass
        if ext == ".pdf":
            doc = fitz.open(str(target))
            try:
                pages = [{"page": i + 1, "text": doc[i].get_text("text")} for i in range(min(len(doc), 20))]
                return {"path": path, "kind": "pdf", "pageCount": len(doc), "pages": pages, "marks": marks_doc}
            finally:
                doc.close()
        text = target.read_text(encoding="utf-8", errors="replace")
        if ext == ".outline":
            return {"path": path, "kind": "outline", "json": json.loads(text), "raw": text}
        return {"path": path, "kind": "text", "text": text, "marks": marks_doc}

    @app.get("/v3/session/{session_id}/state")
    def session_state(session_id: str) -> dict[str, Any]:
        st = store.load(session_id)
        effects, _ = store.read_effects_since(session_id, 0)
        return {
            "sessionId": session_id,
            "readPaths": st.get("readPaths") or [],
            "proposals": list((st.get("proposals") or {}).values()),
            "undoBatches": list((st.get("undoBatches") or {}).values()),
            "effects": [e.model_dump() for e in effects[-50:]],
        }

    @app.post("/v3/runs")
    async def run_stream(req: RunRequest) -> StreamingResponse:
        run_id = f"run_{uuid.uuid4().hex[:8]}"
        cancel_ev = asyncio.Event()
        active_cancels[run_id] = cancel_ev
        out_q: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def emit_trace(data: dict[str, Any]) -> None:
            loop.call_soon_threadsafe(out_q.put_nowait, ("trace", data))

        def emit_effect(eff: KernelEffect) -> None:
            loop.call_soon_threadsafe(out_q.put_nowait, ("effect", eff.model_dump()))

        async def _worker() -> None:
            try:
                result = await run_pydantic_orchestration(
                    pool=pool,
                    store=store,
                    req=req,
                    run_id=run_id,
                    sandbox_dir=sandbox_dir,
                    cancel_event=cancel_ev,
                    emit_trace=emit_trace,
                    emit_effect=emit_effect,
                )
                await out_q.put(("message", result))
            except Exception as exc:
                await out_q.put(("error", {"runId": run_id, "message": str(exc)}))
            finally:
                active_cancels.pop(run_id, None)
                await out_q.put(("done", {"runId": run_id, "sessionId": req.sessionId}))
                await out_q.put(None)

        asyncio.create_task(_worker())

        async def _sse() -> AsyncGenerator[str, None]:
            yield f"event: start\ndata: {json.dumps({'runId': run_id, 'sessionId': req.sessionId, 'engine': 'pydantic-ai'}, ensure_ascii=False)}\n\n"
            while True:
                item = await out_q.get()
                if item is None:
                    break
                ev_name, payload = item
                yield f"event: {ev_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

        return StreamingResponse(_sse(), media_type="text/event-stream")

    @app.post("/v3/runs/{run_id}/cancel")
    async def cancel_run(run_id: str) -> dict[str, Any]:
        ev = active_cancels.get(run_id)
        if ev:
            ev.set()
            return {"ok": True, "runId": run_id, "status": "canceling"}
        return {"ok": False, "runId": run_id, "status": "not_running"}

    @app.post("/v3/proposals/{proposal_id}/decide")
    def decide_proposal(proposal_id: str, body: ProposalDecisionRequest) -> dict[str, Any]:
        drv = OutlineDriver(store, body.sessionId)
        out = drv.apply_proposal(proposal_id) if body.decision == "approved" else drv.reject_proposal(proposal_id)
        return out.model_dump()

    @app.post("/v3/undo/{batch_id}")
    def undo_batch(batch_id: str, sessionId: str) -> dict[str, Any]:
        drv = OutlineDriver(store, sessionId)
        return drv.undo_batch(batch_id).model_dump()

    return app


app = create_app()


def main() -> None:
    port = int(os.environ.get("PORT", "8102"))
    uvicorn.run("vibe_pydantic_ai.server:app", host="127.0.0.1", port=port, reload=False)


if __name__ == "__main__":
    main()
