"""Pydantic AI + pydantic-graph v2 (`GraphBuilder`) 순환 Supervisor Lead 파이프라인 (100% agy ACP 기반).

Graph 구조 (최대 5스텝 동적 위임 루프):
  start_node ──▶ supervisor_lead ──(decision)──┬──▶ resource_step ──▶ coverage_gate ──(decision)──┬──▶ resource_step (coverage loop)
                                               │                                                  ├──▶ supervisor_lead (replan!)
                                               │                                                  └──▶ synthesize ──▶ end_node
                                               ├──▶ outline_step ──(decision)──┬──▶ supervisor_lead (replan!)
                                               │                               └──▶ synthesize ──▶ end_node
                                               └──▶ synthesize ──▶ end_node (finish / direct_chat)
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Optional

from pydantic_ai import Agent
from pydantic_graph import GraphBuilder, StepContext

from ..acp_runtime import AcpPool, AcpTurnResult, run_acp_turn
from ..contracts import (
    HandoffPacket,
    HandoffResult,
    KernelEffect,
    RoutePlan,
    RunMetrics,
    RunRequest,
    SessionStateStore,
    SupervisorDecision,
)
from ..drivers.vault_ops import ResourceDriver, detect_full_read_intent
from .acp_model import AcpModel

PKG_SRC_ROOT = Path(__file__).resolve().parents[2]
SKILLS_DIR = Path(__file__).resolve().parents[1] / "skills"
MAX_SUPERVISOR_STEPS = 5

SUPERVISOR_SYSTEM_PROMPT = """너는 VibeDocStudio 커널의 **Supervisor Lead Orchestrator**다.
직접 파일을 읽거나 수정하지 않고, 아래 두 전문 에이전트 중 지금 단계에 가장 적합한 에이전트에게 작업을 위임하거나(`delegate_resource`, `delegate_outline`), 작업이 완료/단순질의이면 종료(`finish`)를 결정한다.

## 사용 가능한 전문 에이전트 (AgentManifest)
1. `delegate_resource` (`resource-agent`)
   - 기능: 볼트 탐색(ws_overview/ws_collect/ws_grep), 마크다운·텍스트 열람(read_file), PDF 정밀 읽기·bbox 좌표 추출(ws_read_pdf), PDF/이미지 비파괴 오버레이 마킹(res_mark_upsert), 지식 덱 조사(knowledge_*).
   - 제약: `.outline` 파일은 절대 수정할 수 없음.
   - 중요: 이후 `outline-agent`가 원천 문서를 `<<resource: ...>>` 태그로 인용하려면(H15 게이트) 먼저 `resource-agent`가 해당 문서를 열람해 `readPaths`에 기록해 두어야 한다.
2. `delegate_outline` (`outline-agent`)
   - 기능: `.outline` 구조 조회(ol_map/ol_read/ol_find), 신규 `.outline` 생성(ol_create), Staged 11종 패치(ol_propose_patch), 근거·이미지 첨부(ol_attach_resource).
   - 제약: 볼트의 `.md`/`.pdf` 외부 원천 파일은 직접 읽을 수 없음. (선행 `resource-agent` 조사 결과와 `readPaths`를 넘겨받아 사용)
3. `finish`
   - 이미 모든 요구사항이 완료되었거나, 파일/아웃라인 조작 없이 바로 답변 가능한 단순 대화·질문일 때 선택.

## 판단 원칙
- `[사용자 첨부 컨텍스트]`의 `surface`(`outline` vs `markdown`/`pdf`)와 `role`(`target` vs `reference`)을 1급 팩트로 최우선 해석하라.
- 외부 MD/PDF 조사 없이 아웃라인 불릿만 편집/삭제/추가/수정/재정리하는 요청(예: `@불릿` 첨부 + "요일 빼줘", "날짜 적어줘", "하위 항목 정리해줘") → `action: "delegate_outline"`, `nextAfter: "finish"`.
- 아웃라인 수정 없이 볼트 자료/PDF/결정카드 조사·비교·마킹만 필요한 요청 → `action: "delegate_resource"`, `nextAfter: "finish"` (전수 확인 요청이면 `fullReadRequired: true`).
- 자료 조사와 아웃라인 반영이 모두 필요한 복합 요청 → 1단계로 `delegate_resource` + `nextAfter: "replan"`을 호출하고, 다음 턴에서 조사 결과를 확인한 뒤 `delegate_outline` + `nextAfter: "finish"`를 호출하라.
- 아웃라인 내용을 먼저 읽고 그 기준으로 외부 자료를 찾아 다시 아웃라인을 보강해야 하는 역방향 복합 요청 → `delegate_outline`(읽기 전용 지시, `nextAfter: "replan"`) → `delegate_resource`(`nextAfter: "replan"`) → `delegate_outline`(패치 제출, `nextAfter: "finish"`).
- 이전 스텝에서 전문 에이전트가 실패했거나 작업이 덜 끝났으면 보완 지시로 재위임하고, 이미 끝났으면 `action: "finish"`로 최종 통합 응답을 작성하라.

## 출력 형식 (반드시 아래 JSON 객체 1개만 출력, 설명 문장 금지)
{
  "action": "delegate_resource | delegate_outline | finish",
  "reasoning": "판단 이유 1줄",
  "goal": "위임할 구체적 작업 지시 (finish일 때는 빈 문자열)",
  "targetOutlinePath": "대상 .outline 경로 또는 null",
  "fullReadRequired": false,
  "nextAfter": "finish | replan",
  "finalResponse": "action이 finish일 때 사용자에게 전달할 최종 응답"
}
"""


def load_skill(skill_folder: str) -> str:
    p = SKILLS_DIR / skill_folder / "SKILL.md"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def build_domain_mcp_spec(
    domain: str,
    state_dir: Path,
    session_id: str,
    *,
    include_kdeck: bool = False,
) -> list[dict[str, Any]]:
    args = [
        "-m",
        "vibe_pydantic_ai.mcp_server.stdio_server",
        "--domain",
        domain,
        "--state-dir",
        str(state_dir.resolve()),
        "--session-id",
        session_id,
    ]
    if include_kdeck:
        args.append("--include-kdeck")
    py_path = str(PKG_SRC_ROOT)
    existing_pp = os.environ.get("PYTHONPATH", "")
    full_pp = f"{py_path}{os.pathsep}{existing_pp}" if existing_pp else py_path
    return [
        {
            "name": f"vibe-{domain}",
            "command": sys.executable,
            "args": args,
            "env": [
                {"name": "PYTHONPATH", "value": full_pp},
                {"name": "VIBE_STATE_DIR", "value": str(state_dir.resolve())},
                {"name": "VIBE_SESSION_ID", "value": session_id},
            ],
        }
    ]


def _default_target_outline(req: RunRequest) -> Optional[str]:
    if req.outlineScope and req.outlineScope.path:
        return req.outlineScope.path
    for c in req.contextRefs:
        if c.anchor.surface == "outline" and c.anchor.path:
            return c.anchor.path
    if req.activePath and req.activePath.endswith(".outline"):
        return req.activePath
    return None


def _emergency_fallback_decision(req: RunRequest) -> SupervisorDecision:
    p = req.prompt or ""
    full_read, _ = detect_full_read_intent(p)
    target_ol = _default_target_outline(req)
    has_outline_ref = any(c.anchor.surface == "outline" for c in req.contextRefs) or bool(
        req.outlineScope and req.outlineScope.active
    )
    has_resource_ref = any(c.anchor.surface in ("markdown", "pdf", "image") for c in req.contextRefs) or (
        req.activeResourceViewer is not None
    )
    if has_outline_ref and has_resource_ref:
        return SupervisorDecision(
            action="delegate_resource",
            reasoning="비상 폴백: outline+resource 첨부 동반 → resource 먼저 조사 후 replan",
            goal=p,
            targetOutlinePath=target_ol,
            fullReadRequired=full_read,
            nextAfter="replan",
        )
    if has_outline_ref:
        return SupervisorDecision(
            action="delegate_outline",
            reasoning="비상 폴백: outline 앵커/범위 첨부 감지",
            goal=p,
            targetOutlinePath=target_ol,
            nextAfter="finish",
        )
    return SupervisorDecision(
        action="delegate_resource",
        reasoning="비상 폴백: 기본 resource 조사",
        goal=p,
        fullReadRequired=full_read,
        nextAfter="finish",
    )


def _extract_json_object(text: str) -> Optional[dict[str, Any]]:
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _derive_route_pattern(history: list[dict[str, Any]], forced: str) -> str:
    if forced == "resource":
        return "direct_resource"
    if forced == "outline":
        return "direct_outline"
    if forced == "resource_to_outline":
        return "sequential_resource_to_outline"
    agents = [h.get("agentId") for h in history]
    if not agents:
        return "direct_chat"
    if all(a == "resource-agent" for a in agents):
        return "direct_resource"
    if all(a == "outline-agent" for a in agents):
        return "direct_outline"
    if agents == ["resource-agent", "outline-agent"]:
        return "sequential_resource_to_outline"
    return "supervisor_dynamic"


def _format_history_for_prompt(history: list[dict[str, Any]]) -> str:
    if not history:
        return "(아직 완료된 하위 에이전트 실행 없음)"
    blocks: list[str] = []
    for idx, item in enumerate(history, 1):
        blocks.append(
            f"[스텝 {idx} · {item.get('agentId')} · status={item.get('status')}]\n"
            f"- 위임 지시: {item.get('goal', '')}\n"
            f"- 결과 요약:\n{item.get('summaryForLead', '')[:2400]}"
        )
    return "\n\n".join(blocks)


def _decide_forced(req: RunRequest, history: list[dict[str, Any]]) -> SupervisorDecision:
    p = req.prompt or ""
    full_read, _ = detect_full_read_intent(p)
    target_ol = _default_target_outline(req)
    if req.forceRoute == "resource":
        if not history:
            return SupervisorDecision(
                action="delegate_resource",
                reasoning="강제 라우팅: resource-agent",
                goal=p,
                fullReadRequired=full_read,
                nextAfter="finish",
            )
        return SupervisorDecision(action="finish", reasoning="강제 resource 완료")
    if req.forceRoute == "outline":
        if not history:
            return SupervisorDecision(
                action="delegate_outline",
                reasoning="강제 라우팅: outline-agent",
                goal=p,
                targetOutlinePath=target_ol,
                nextAfter="finish",
            )
        return SupervisorDecision(action="finish", reasoning="강제 outline 완료")
    if not history:
        return SupervisorDecision(
            action="delegate_resource",
            reasoning="강제 라우팅 1단계: resource-agent 근거 조사",
            goal=f"요청에 필요한 볼트/PDF 원문 근거를 정확히 조사하고 핵심 발췌를 정리하라: {p}",
            fullReadRequired=full_read,
            nextAfter="replan",
        )
    if len(history) == 1:
        return SupervisorDecision(
            action="delegate_outline",
            reasoning="강제 라우팅 2단계: outline-agent Staged 반영",
            goal=f"선행 조사 결과를 바탕으로 대상 .outline 에 Staged 패치를 제출하라: {p}",
            targetOutlinePath=target_ol,
            nextAfter="finish",
        )
    return SupervisorDecision(action="finish", reasoning="강제 resource→outline 완료")


@dataclass
class KernelDeps:
    pool: AcpPool
    store: SessionStateStore
    req: RunRequest
    run_id: str
    sandbox_dir: Path
    cancel_event: asyncio.Event
    emit_trace: Callable[[dict[str, Any]], None]
    emit_effect: Callable[[KernelEffect], None]
    use_llm_router: bool = True
    effect_offset: int = 0

    def flush_new_effects(self) -> list[KernelEffect]:
        effects, new_off = self.store.read_effects_since(self.req.sessionId, self.effect_offset)
        self.effect_offset = new_off
        for eff in effects:
            self.emit_effect(eff)
        return effects


@dataclass
class KernelGraphState:
    started_at: float = field(default_factory=time.monotonic)
    current_decision: Optional[SupervisorDecision] = None
    specialist_history: list[dict[str, Any]] = field(default_factory=list)
    last_result: Optional[HandoffResult] = None
    final_response: str = ""
    supervisor_steps: int = 0
    coverage_nudge_count: int = 0
    coverage_nudge_prompt: str = ""
    total_tool_calls: int = 0
    handoff_count: int = 0
    lint_blocks: int = 0


def _build_kernel_graph():
    g = GraphBuilder(
        name="vibe_pydantic_supervisor_graph",
        state_type=KernelGraphState,
        deps_type=KernelDeps,
        input_type=None,
        output_type=dict[str, Any],
    )

    @g.step
    async def supervisor_lead(ctx: StepContext[KernelGraphState, KernelDeps, Any]) -> Literal["resource", "outline", "finish"]:
        deps = ctx.deps
        if deps.cancel_event.is_set() or ctx.state.supervisor_steps >= MAX_SUPERVISOR_STEPS:
            ctx.state.current_decision = SupervisorDecision(
                action="finish",
                reasoning="취소 또는 최대 Supervisor 스텝 도달",
            )
            return "finish"

        ctx.state.supervisor_steps += 1
        ctx.state.coverage_nudge_count = 0
        ctx.state.coverage_nudge_prompt = ""
        deps.emit_effect(
            KernelEffect(
                type="run.progress",
                payload={
                    "runId": deps.run_id,
                    "phase": "routing",
                    "agentId": "lead-orchestrator",
                    "step": ctx.state.supervisor_steps,
                },
            )
        )

        if deps.req.forceRoute != "auto":
            decision = _decide_forced(deps.req, ctx.state.specialist_history)
        elif not deps.use_llm_router:
            decision = (
                SupervisorDecision(action="finish", reasoning="단일 스텝 완료")
                if ctx.state.specialist_history
                else _emergency_fallback_decision(deps.req)
            )
        else:
            st = deps.store.load(deps.req.sessionId)
            read_paths = st.get("readPaths") or []
            proposals = list((st.get("proposals") or {}).keys())
            full_read_hint, _ = detect_full_read_intent(deps.req.prompt or "")
            target_ol = _default_target_outline(deps.req)

            lead_lines = [
                f"[원본 사용자 요청] {deps.req.prompt}",
                f"[활성 파일] {deps.req.activePath or '없음'}",
                f"[기본 대상 .outline 후보] {target_ol or '없음'}",
                f"[outlineScope 잠금] {deps.req.outlineScope.model_dump() if deps.req.outlineScope else '없음'}",
                f"[열린 PDF/이미지 뷰어] {deps.req.activeResourceViewer.model_dump() if deps.req.activeResourceViewer else '없음'}",
                f"[권한 모드] {deps.req.permissionMode}",
                f"[현재 세션 readPaths ({len(read_paths)}건)] {read_paths}",
                f"[현재 Staged 제안 목록] {proposals}",
                f"[전수 조사 키워드 감지 힌트] {full_read_hint}",
            ]
            if deps.req.contextRefs:
                lead_lines.append(
                    "[사용자 첨부 컨텍스트] "
                    + json.dumps([c.model_dump() for c in deps.req.contextRefs], ensure_ascii=False)
                )
            lead_lines.append(
                f"[지금까지 완료된 하위 에이전트 실행 이력 ({len(ctx.state.specialist_history)}/{MAX_SUPERVISOR_STEPS})]\n"
                + _format_history_for_prompt(ctx.state.specialist_history)
            )

            model = AcpModel(
                deps.pool,
                model_name="gemini-3.8-flash-low",
                sandbox_dir=deps.sandbox_dir,
                cancel_event=deps.cancel_event,
                timeout_sec=40.0,
            )
            lead_agent = Agent(model=model, instructions=SUPERVISOR_SYSTEM_PROMPT)
            r = await lead_agent.run("\n\n".join(lead_lines))
            raw_out = str(r.output or "")
            parsed = _extract_json_object(raw_out)
            if parsed and parsed.get("action") in ("delegate_resource", "delegate_outline", "finish"):
                next_after = parsed.get("nextAfter")
                if next_after not in ("finish", "replan"):
                    next_after = "finish"
                decision = SupervisorDecision(
                    action=parsed["action"],
                    reasoning=str(parsed.get("reasoning") or "Supervisor 판단"),
                    goal=str(parsed.get("goal") or deps.req.prompt),
                    targetOutlinePath=parsed.get("targetOutlinePath") or target_ol,
                    fullReadRequired=bool(parsed.get("fullReadRequired", full_read_hint)),
                    nextAfter=next_after,
                    finalResponse=str(parsed.get("finalResponse") or ""),
                )
            elif ctx.state.specialist_history:
                decision = SupervisorDecision(action="finish", reasoning="Supervisor 파싱 폴백(이력 존재)", finalResponse=raw_out)
            else:
                decision = _emergency_fallback_decision(deps.req)

        ctx.state.current_decision = decision
        deps.emit_trace(
            {
                "kind": "supervisor_decision",
                "engine": "pydantic-ai",
                "step": ctx.state.supervisor_steps,
                "action": decision.action,
                "nextAfter": decision.nextAfter,
                "reasoning": decision.reasoning,
                "fullReadRequired": decision.fullReadRequired,
            }
        )
        if decision.action == "finish":
            ctx.state.final_response = decision.finalResponse
            return "finish"
        return "outline" if decision.action == "delegate_outline" else "resource"

    @g.step
    async def resource_step(ctx: StepContext[KernelGraphState, KernelDeps, Any]) -> None:
        deps = ctx.deps
        decision = ctx.state.current_decision or SupervisorDecision(action="delegate_resource", goal=deps.req.prompt)
        ctx.state.handoff_count += 1
        handoff = HandoffPacket(
            parentRunId=deps.run_id,
            sessionId=deps.req.sessionId,
            targetAgentId="resource-agent",
            goal=ctx.state.coverage_nudge_prompt or decision.goal or deps.req.prompt,
            readPathsSnapshot=deps.store.get_read_paths(deps.req.sessionId),
            permissionMode=deps.req.permissionMode,
        )
        ctx.state.coverage_nudge_prompt = ""
        deps.emit_trace({"kind": "handoff_start", "agentId": "resource-agent", "handoffId": handoff.handoffId, "goal": handoff.goal[:200]})
        deps.emit_effect(KernelEffect(type="run.progress", payload={"runId": deps.run_id, "phase": "resource-investigation", "agentId": "resource-agent"}))

        skill_parts = [load_skill("resource_investigation")]
        if deps.req.hasKnowledgeDecks:
            skill_parts.append(load_skill("knowledge_deck_reader"))
        sys_prompt = (
            "너는 `resource-agent` (볼트 리소스·PDF·지식 덱 조사 전담 에이전트)다.\n"
            "허용된 MCP 도구(vibe-resource: ws_*, read_file, ws_read_pdf, res_mark_*)만 사용하라.\n"
            "절대 .outline 파일을 직접 수정하지 말고, 확인된 사실과 정확한 출처(<<resource: 경로 #앵커 | 발췌>>)만 간결하게 보고하라.\n\n"
            + "\n\n".join(skill_parts)
        )
        context_lines = [
            f"[작업 지시] {handoff.goal}",
            f"[볼트 루트] {deps.req.vaultRoot}",
            f"[활성 파일] {deps.req.activePath or '없음'}",
            f"[열린 PDF/이미지 뷰어] {deps.req.activeResourceViewer.model_dump() if deps.req.activeResourceViewer else '없음'}",
            f"[권한 모드] {deps.req.permissionMode}",
            f"[현재 세션 readPaths] {handoff.readPathsSnapshot}",
        ]
        if deps.req.contextRefs:
            context_lines.append("[사용자 첨부 컨텍스트] " + json.dumps([c.model_dump() for c in deps.req.contextRefs], ensure_ascii=False))
        if ctx.state.specialist_history:
            context_lines.append(f"[선행 스텝 결과 참고]\n{_format_history_for_prompt(ctx.state.specialist_history)}")

        mcp_spec = build_domain_mcp_spec(
            "resource",
            deps.store.state_dir,
            deps.req.sessionId,
            include_kdeck=deps.req.hasKnowledgeDecks,
        )

        def _on_ev(ev: dict[str, Any]) -> None:
            if ev.get("type") == "tool_call":
                deps.emit_trace({"kind": "mcp_tool", "agentId": "resource-agent", "tool": ev["tool"]})
                deps.flush_new_effects()

        reads_before = set(deps.store.get_read_paths(deps.req.sessionId))
        res: AcpTurnResult = await run_acp_turn(
            deps.pool,
            prompt="\n\n".join(context_lines),
            model=deps.req.model,
            sandbox_dir=deps.sandbox_dir,
            mcp_servers=mcp_spec,
            system_prompt=sys_prompt,
            additional_directories=[deps.req.vaultRoot],
            cancel_event=deps.cancel_event,
            on_event=_on_ev,
            timeout_sec=float(handoff.budget.timeoutSec),
        )
        ctx.state.total_tool_calls += len(res.tool_calls)
        new_effects = deps.flush_new_effects()
        reads_after = deps.store.get_read_paths(deps.req.sessionId)
        read_delta = [p for p in reads_after if p not in reads_before]

        hres = HandoffResult(
            handoffId=handoff.handoffId,
            agentId="resource-agent",
            status="canceled" if res.stop_reason == "canceled" else ("failed" if res.error else "done"),
            summaryForLead=res.text or (res.error or ""),
            readPathsDelta=read_delta,
            effects=new_effects,
            toolCalls=res.tool_calls,
            durationMs=res.duration_ms,
            rawText=res.text,
        )
        ctx.state.last_result = hres
        ctx.state.specialist_history.append({**hres.model_dump(), "goal": handoff.goal})
        deps.emit_trace({
            "kind": "handoff_done",
            "agentId": "resource-agent",
            "handoffId": handoff.handoffId,
            "status": hres.status,
            "durationMs": res.duration_ms,
            "toolCount": len(res.tool_calls),
            "readPathsDelta": read_delta,
        })

    @g.step
    async def coverage_gate(
        ctx: StepContext[KernelGraphState, KernelDeps, None],
    ) -> Literal["loop_resource", "replan", "go_synthesize"]:
        deps = ctx.deps
        decision = ctx.state.current_decision or SupervisorDecision()
        if decision.fullReadRequired and ctx.state.coverage_nudge_count < 1 and not deps.cancel_event.is_set():
            cov = ResourceDriver(deps.store, deps.req.sessionId).ws_coverage()
            unread = list((cov.data or {}).get("unread") or [])
            if unread:
                ctx.state.coverage_nudge_count += 1
                ctx.state.coverage_nudge_prompt = (
                    f"[작업 공간 확인] 전수 확인 요청인데 미열람 파일 {len(unread)}건이 남았습니다: {', '.join(unread[:10])}\n"
                    "요청 범위 파일은 read_file/ws_read_pdf 로 보완 열람하고, 범위 밖이면 '나머지는 요청 범위 밖'이라 명시하라."
                )
                deps.emit_trace({"kind": "coverage_nudge", "nudge": ctx.state.coverage_nudge_count, "unreadCount": len(unread)})
                return "loop_resource"

        if deps.cancel_event.is_set() or ctx.state.supervisor_steps >= MAX_SUPERVISOR_STEPS:
            return "go_synthesize"
        if decision.nextAfter == "replan" or (ctx.state.last_result and ctx.state.last_result.status != "done"):
            return "replan"
        return "go_synthesize"

    @g.step
    async def outline_step(
        ctx: StepContext[KernelGraphState, KernelDeps, Any],
    ) -> Literal["replan", "go_synthesize"]:
        deps = ctx.deps
        decision = ctx.state.current_decision or SupervisorDecision(action="delegate_outline", goal=deps.req.prompt)
        ctx.state.handoff_count += 1
        read_paths = deps.store.get_read_paths(deps.req.sessionId)
        handoff = HandoffPacket(
            parentRunId=deps.run_id,
            sessionId=deps.req.sessionId,
            targetAgentId="outline-agent",
            goal=decision.goal or deps.req.prompt,
            readPathsSnapshot=read_paths,
            permissionMode=deps.req.permissionMode,
        )
        deps.emit_trace({"kind": "handoff_start", "agentId": "outline-agent", "handoffId": handoff.handoffId, "readPathsCount": len(read_paths)})
        deps.emit_effect(KernelEffect(type="run.progress", payload={"runId": deps.run_id, "phase": "outline-authoring", "agentId": "outline-agent"}))

        sys_prompt = (
            "너는 `outline-agent` (.outline 전용 편집 에이전트)다.\n"
            "허용된 MCP 도구(vibe-outline: ol_map, ol_read, ol_find, ol_create, ol_propose_patch, ol_attach_resource)만 사용하라.\n"
            "반드시 ol_map 또는 ol_read 로 최신 baseHash 와 nodeId 를 확인한 뒤 ol_propose_patch 로 Staged 변경안을 제출하라.\n"
            "린트 오류(H01~H15)가 반환되면 즉시 교정해 재제출하라.\n\n"
            + load_skill("outline_authoring")
        )
        prompt_parts = [
            f"[작업 지시] {handoff.goal}",
            f"[대상 .outline 경로] {decision.targetOutlinePath or _default_target_outline(deps.req) or '볼트 내 .outline 확인 필요'}",
            f"[outlineScope 잠금] {deps.req.outlineScope.model_dump() if deps.req.outlineScope else '없음'}",
            f"[권한 모드] {deps.req.permissionMode}",
            f"[세션 열람 완료 원천(readPaths — H15 통과 가능)] {read_paths}",
        ]
        if deps.req.contextRefs:
            prompt_parts.append("[사용자 첨부 컨텍스트] " + json.dumps([c.model_dump() for c in deps.req.contextRefs], ensure_ascii=False))
        if ctx.state.specialist_history:
            prompt_parts.append(f"[선행 스텝 조사/실행 결과]\n{_format_history_for_prompt(ctx.state.specialist_history)}")

        mcp_spec = build_domain_mcp_spec("outline", deps.store.state_dir, deps.req.sessionId)

        def _on_ev(ev: dict[str, Any]) -> None:
            if ev.get("type") == "tool_call":
                tool_info = ev["tool"]
                raw_out = str(tool_info.get("rawOutput") or "")
                if any(f"H{i:02d}(" in raw_out for i in range(1, 16)):
                    ctx.state.lint_blocks += 1
                deps.emit_trace({"kind": "mcp_tool", "agentId": "outline-agent", "tool": tool_info})
                deps.flush_new_effects()

        res: AcpTurnResult = await run_acp_turn(
            deps.pool,
            prompt="\n\n".join(prompt_parts),
            model=deps.req.model,
            sandbox_dir=deps.sandbox_dir,
            mcp_servers=mcp_spec,
            system_prompt=sys_prompt,
            additional_directories=[deps.req.vaultRoot],
            cancel_event=deps.cancel_event,
            on_event=_on_ev,
            timeout_sec=float(handoff.budget.timeoutSec),
        )
        ctx.state.total_tool_calls += len(res.tool_calls)
        new_effects = deps.flush_new_effects()
        hres = HandoffResult(
            handoffId=handoff.handoffId,
            agentId="outline-agent",
            status="canceled" if res.stop_reason == "canceled" else ("failed" if res.error else "done"),
            summaryForLead=res.text or (res.error or ""),
            effects=new_effects,
            toolCalls=res.tool_calls,
            durationMs=res.duration_ms,
            rawText=res.text,
        )
        ctx.state.last_result = hres
        ctx.state.specialist_history.append({**hres.model_dump(), "goal": handoff.goal})
        deps.emit_trace({
            "kind": "handoff_done",
            "agentId": "outline-agent",
            "handoffId": handoff.handoffId,
            "status": hres.status,
            "durationMs": res.duration_ms,
            "toolCount": len(res.tool_calls),
        })

        if deps.cancel_event.is_set() or ctx.state.supervisor_steps >= MAX_SUPERVISOR_STEPS:
            return "go_synthesize"
        if decision.nextAfter == "replan" or hres.status != "done":
            return "replan"
        return "go_synthesize"

    @g.step
    async def synthesize(ctx: StepContext[KernelGraphState, KernelDeps, Any]) -> dict[str, Any]:
        deps = ctx.deps
        history = ctx.state.specialist_history
        pattern = _derive_route_pattern(history, deps.req.forceRoute)

        if ctx.state.final_response.strip():
            final_text = ctx.state.final_response.strip()
        elif len(history) == 1:
            final_text = str(history[0].get("summaryForLead") or "")
        elif len(history) > 1:
            sections = []
            for idx, item in enumerate(history, 1):
                label = "자료 조사 결과" if item.get("agentId") == "resource-agent" else "아웃라인 작업 결과"
                sections.append(f"### {idx}. {label} (`{item.get('agentId')}`)\n{item.get('summaryForLead', '(없음)')}")
            final_text = "\n\n".join(sections)
        else:
            final_text = ""

        last_dec = ctx.state.current_decision or SupervisorDecision()
        plan = RoutePlan(
            pattern=pattern,  # type: ignore[arg-type]
            reasoning=last_dec.reasoning or f"Supervisor {len(history)}스텝 완료",
            targetOutlinePath=last_dec.targetOutlinePath or _default_target_outline(deps.req),
            fullReadRequired=last_dec.fullReadRequired,
        )
        duration_ms = int((time.monotonic() - ctx.state.started_at) * 1000)
        read_paths = deps.store.get_read_paths(deps.req.sessionId)
        metrics = RunMetrics(
            engine="pydantic-ai",
            model=deps.req.model,
            routePattern=plan.pattern,
            durationMs=duration_ms,
            toolCallCount=ctx.state.total_tool_calls,
            handoffCount=ctx.state.handoff_count,
            readPathCount=len(read_paths),
            effectCount=deps.store.effect_count(deps.req.sessionId),
            lintBlocks=ctx.state.lint_blocks,
            coverageNudges=ctx.state.coverage_nudge_count,
        )
        return {
            "runId": deps.run_id,
            "sessionId": deps.req.sessionId,
            "text": final_text,
            "routePlan": plan.model_dump(),
            "readPaths": read_paths,
            "metrics": metrics.model_dump(),
        }

    g.add(
        g.edge_from(g.start_node).to(supervisor_lead),
        g.edge_from(supervisor_lead).to(
            g.decision()
            .branch(g.match(str, matches=lambda v: v == "resource").to(resource_step))
            .branch(g.match(str, matches=lambda v: v == "outline").to(outline_step))
            .branch(g.match(str, matches=lambda v: v == "finish").to(synthesize))
        ),
        g.edge_from(resource_step).to(coverage_gate),
        g.edge_from(coverage_gate).to(
            g.decision()
            .branch(g.match(str, matches=lambda v: v == "loop_resource").to(resource_step))
            .branch(g.match(str, matches=lambda v: v == "replan").to(supervisor_lead))
            .branch(g.match(str, matches=lambda v: v == "go_synthesize").to(synthesize))
        ),
        g.edge_from(outline_step).to(
            g.decision()
            .branch(g.match(str, matches=lambda v: v == "replan").to(supervisor_lead))
            .branch(g.match(str, matches=lambda v: v == "go_synthesize").to(synthesize))
        ),
        g.edge_from(synthesize).to(g.end_node),
    )
    return g.build()


KERNEL_GRAPH = _build_kernel_graph()


async def run_pydantic_orchestration(
    *,
    pool: AcpPool,
    store: SessionStateStore,
    req: RunRequest,
    run_id: str,
    sandbox_dir: Path,
    cancel_event: asyncio.Event,
    emit_trace: Callable[[dict[str, Any]], None],
    emit_effect: Callable[[KernelEffect], None],
    use_llm_router: bool = True,
) -> dict[str, Any]:
    """실제 `pydantic_graph` v2 순환 Supervisor Graph 파이프라인을 구동한다."""
    store.init_run(req)
    deps = KernelDeps(
        pool=pool,
        store=store,
        req=req,
        run_id=run_id,
        sandbox_dir=sandbox_dir,
        cancel_event=cancel_event,
        emit_trace=emit_trace,
        emit_effect=emit_effect,
        use_llm_router=use_llm_router,
        effect_offset=store.effect_count(req.sessionId),
    )
    state = KernelGraphState()
    return await KERNEL_GRAPH.run(state=state, deps=deps)
