"""실제 agy ACP 라이브 하네스 검증 러너 (resource · outline · outline+resource 연동)."""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import fitz

from vibe_google_adk.acp_runtime import AcpPool
from vibe_google_adk.agents.adk_agents import run_adk_orchestration
from vibe_google_adk.contracts import KernelEffect, RunRequest, SessionStateStore
from vibe_google_adk.drivers.outline_ops import OutlineDriver


def build_eval_vault(root: Path) -> Path:
    vault = root / "eval_vault"
    (vault / "decisions").mkdir(parents=True, exist_ok=True)
    (vault / "templates").mkdir(parents=True, exist_ok=True)
    (vault / "sources").mkdir(parents=True, exist_ok=True)

    (vault / "decisions" / "D01_보안정책.md").write_text(
        "---\n유형: 결정\n상태: 확정\n---\n# D01 보안 정책\n모든 테넌트 데이터는 AES-256 암호화를 의무 적용한다.\n",
        encoding="utf-8",
    )
    (vault / "decisions" / "D02_초안.md").write_text(
        "---\n유형: 결정\n상태: 검토 중\n---\n# D02 초안\n아직 확정되지 않은 초안입니다.\n",
        encoding="utf-8",
    )
    (vault / "templates" / "!(Template) 결정카드.md").write_text("---\n유형: 템플릿\n---\n# 템플릿\n", encoding="utf-8")
    (vault / "회의록_1215.md").write_text(
        "---\n유형: 회의\n---\n# 12.15 회의록\n1차 출시는 2027-02-03 으로 최종 확정되었으며, 보안 기준은 AES-256이다.\n",
        encoding="utf-8",
    )
    pdf = fitz.open()
    pg = pdf.new_page()
    pg.insert_text((72, 100), "RFP Security: Tenant AES-256 Encryption Mandatory.")
    pg.insert_text((72, 140), "Launch Milestone: 2027-02-03 Target Gate.")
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


async def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="vibe_adk_live_"))
    vault = build_eval_vault(tmp)
    store = SessionStateStore(tmp / "state")
    pool = AcpPool(sandbox_dir=tmp / "sandbox")
    model = sys.argv[1] if len(sys.argv) > 1 else "gemini-3.8-flash-low"

    queries = [
        ("RES-03", "resource", "sources/제안요청서.pdf 파일을 ws_read_pdf(page=1, with_boxes=true)로 읽고 핵심 보안 요구사항을 res_mark_upsert 로 1건 마킹해 줘."),
        ("OL-02", "outline", "주요 일정.outline 의 PLN-01 노드를 ol_read 로 확인한 뒤 하위에 '1차 스펙 검증 완료' 불릿 1개를 ol_propose_patch 로 Staged 제안해 줘."),
        ("COMBO-01", "resource_to_outline", "회의록_1215.md 를 read_file 로 읽고 확정된 출시일을 확인한 뒤, 주요 일정.outline 의 PLN-01 하위에 <<resource: 회의록_1215.md #L5-L5 | ...>> 근거 태그와 함께 ol_propose_patch 로 Staged 제안해 줘."),
    ]
    try:
        for qid, force, prompt in queries:
            sid = f"live-{qid.lower()}"
            traces: list[dict[str, Any]] = []
            effects: list[dict[str, Any]] = []
            req = RunRequest(
                sessionId=sid,
                prompt=prompt,
                vaultRoot=str(vault),
                activePath="주요 일정.outline",
                model=model,
                forceRoute=force,  # type: ignore[arg-type]
            )
            res = await run_adk_orchestration(
                pool=pool,
                store=store,
                req=req,
                run_id=f"run_{qid}",
                sandbox_dir=tmp / "sandbox",
                cancel_event=asyncio.Event(),
                emit_trace=traces.append,
                emit_effect=lambda e: effects.append(e.model_dump()),
            )
            effect_types = [e["type"] for e in effects]
            st = store.load(sid)
            proposals = list((st.get("proposals") or {}).values())
            print(f"\n=== [GOOGLE-ADK LIVE] {qid} ({force}) ===")
            print("metrics:", json.dumps(res["metrics"], ensure_ascii=False))
            print("readPaths:", res["readPaths"])
            print("effects:", effect_types)
            print("proposals:", len(proposals))
            print("reply:", res["text"][:260].replace("\n", " "))
            if proposals:
                pid = proposals[-1]["proposalId"]
                app_res = OutlineDriver(store, sid).apply_proposal(pid)
                print("apply_proposal:", app_res.ok, app_res.for_llm)
    finally:
        pool.close()


if __name__ == "__main__":
    asyncio.run(main())
