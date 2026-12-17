"""Google ADK 네이티브 동적 Supervisor Lead 오케스트레이션 파이프라인 (100% agy ACP 기반).

ADK `LoopAgent` 구조 (최대 5스텝 동적 위임):
  AcpSupervisorLeadAgent (LLM 판단: delegate_resource | delegate_outline | finish)
    ├─ LoopAgent([AcpResourceAgent, AcpCoverageGateAgent], max_iterations=2)
    ├─ AcpOutlineAgent
    └─ AcpStepCompletionAgent (nextAfter == "finish" 시 즉시 탈출, "replan" 시 Lead 재판단)

- 단순 질의: Lead 1턴 → finish (도구 0회)
- 단일 편집/조사: Lead 1턴 → 전문 에이전트 1턴 → 즉시 종료 (nextAfter="finish")
- 복합 워크플로우 (resource→outline, outline→resource→outline 등): Lead가 결과를 보고 동적 재계획
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, AsyncGenerator, Callable, Optional

from google.adk.agents import BaseAgent, LoopAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event, EventActions
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import ConfigDict, PrivateAttr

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
        "vibe_google_adk.mcp_server.stdio_server",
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
    """Supervisor LLM 출력 파싱 실패 시에만 쓰는 최소 안전망 (첨부 앵커 우선)."""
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


def _adk_event(author: str, text: str, state_delta: Optional[dict[str, Any]] = None, escalate: bool = False) -> Event:
    actions = EventActions(state_delta=state_delta or {}, escalate=escalate or None)
    return Event(
        author=author,
        content=types.Content(role="model", parts=[types.Part(text=text)]),
        actions=actions,
    )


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


class _RuntimeHolder:
    """ADK BaseAgent 간 공유 실행 컨텍스트 (비직렬화 런타임 핸들)."""

    def __init__(
        self,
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
    ) -> None:
        self.pool = pool
        self.store = store
        self.req = req
        self.run_id = run_id
        self.sandbox_dir = sandbox_dir
        self.cancel_event = cancel_event
        self.emit_trace = emit_trace
        self.emit_effect = emit_effect
        self.use_llm_router = use_llm_router
        self.effect_offset = store.effect_count(req.sessionId)
        self.total_tool_calls = 0
        self.handoff_count = 0
        self.lint_blocks = 0
        self.coverage_nudges = 0
        self.supervisor_turns = 0

    def flush_new_effects(self) -> list[KernelEffect]:
        effects, new_off = self.store.read_effects_since(self.req.sessionId, self.effect_offset)
        self.effect_offset = new_off
        for eff in effects:
            self.emit_effect(eff)
        return effects


class AcpSupervisorLeadAgent(BaseAgent):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    _rt: _RuntimeHolder = PrivateAttr()

    def __init__(self, rt: _RuntimeHolder) -> None:
        super().__init__(name="supervisor_lead", description="동적 멀티 에이전트 Supervisor Lead (도구 0개 · JSON 계획)")
        self._rt = rt

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        rt = self._rt
        history: list[dict[str, Any]] = list(ctx.session.state.get("specialist_history") or [])
        step_idx = len(history) + 1
        rt.emit_effect(
            KernelEffect(
                type="run.progress",
                payload={"runId": rt.run_id, "phase": "routing", "agentId": "lead-orchestrator", "step": step_idx},
            )
        )

        # 1) UI/테스트에서 명시적 forceRoute 지정 시 결정적 실행
        if rt.req.forceRoute != "auto":
            decision = self._decide_forced(rt.req, history)
        elif not rt.use_llm_router:
            decision = (
                SupervisorDecision(action="finish", reasoning="단일 스텝 완료")
                if history
                else _emergency_fallback_decision(rt.req)
            )
        else:
            decision = await self._decide_with_llm(rt, history)

        rt.emit_trace(
            {
                "kind": "supervisor_decision",
                "engine": "google-adk",
                "step": step_idx,
                "action": decision.action,
                "nextAfter": decision.nextAfter,
                "reasoning": decision.reasoning,
                "fullReadRequired": decision.fullReadRequired,
            }
        )

        if decision.action == "finish":
            yield _adk_event(
                self.name,
                decision.finalResponse or f"[Supervisor 완료] {decision.reasoning}",
                state_delta={
                    "current_decision": decision.model_dump(),
                    "final_response": decision.finalResponse,
                },
                escalate=True,
            )
            return

        yield _adk_event(
            self.name,
            f"[Supervisor 위임 #{step_idx}] {decision.action} ({decision.nextAfter}) — {decision.reasoning}",
            state_delta={
                "current_decision": decision.model_dump(),
                "coverage_nudge_count": 0,
                "coverage_nudge_prompt": "",
            },
            escalate=False,
        )

    def _decide_forced(self, req: RunRequest, history: list[dict[str, Any]]) -> SupervisorDecision:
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
        # resource_to_outline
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

    async def _decide_with_llm(self, rt: _RuntimeHolder, history: list[dict[str, Any]]) -> SupervisorDecision:
        rt.supervisor_turns += 1
        st = rt.store.load(rt.req.sessionId)
        read_paths = st.get("readPaths") or []
        proposals = list((st.get("proposals") or {}).keys())
        full_read_hint, _ = detect_full_read_intent(rt.req.prompt or "")
        target_ol = _default_target_outline(rt.req)

        lead_lines = [
            f"[원본 사용자 요청] {rt.req.prompt}",
            f"[활성 파일] {rt.req.activePath or '없음'}",
            f"[기본 대상 .outline 후보] {target_ol or '없음'}",
            f"[outlineScope 잠금] {rt.req.outlineScope.model_dump() if rt.req.outlineScope else '없음'}",
            f"[열린 PDF/이미지 뷰어] {rt.req.activeResourceViewer.model_dump() if rt.req.activeResourceViewer else '없음'}",
            f"[권한 모드] {rt.req.permissionMode}",
            f"[현재 세션 readPaths ({len(read_paths)}건)] {read_paths}",
            f"[현재 Staged 제안 목록] {proposals}",
            f"[전수 조사 키워드 감지 힌트] {full_read_hint}",
        ]
        if rt.req.contextRefs:
            lead_lines.append(
                "[사용자 첨부 컨텍스트] "
                + json.dumps([c.model_dump() for c in rt.req.contextRefs], ensure_ascii=False)
            )
        lead_lines.append(f"[지금까지 완료된 하위 에이전트 실행 이력 ({len(history)}/{MAX_SUPERVISOR_STEPS})]\n{_format_history_for_prompt(history)}")

        res = await run_acp_turn(
            rt.pool,
            prompt="\n\n".join(lead_lines),
            model="gemini-3.8-flash-low",
            sandbox_dir=rt.sandbox_dir,
            mcp_servers=[],
            system_prompt=SUPERVISOR_SYSTEM_PROMPT,
            cancel_event=rt.cancel_event,
            timeout_sec=40.0,
        )
        parsed = _extract_json_object(res.text)
        if parsed and parsed.get("action") in ("delegate_resource", "delegate_outline", "finish"):
            next_after = parsed.get("nextAfter")
            if next_after not in ("finish", "replan"):
                next_after = "finish"
            return SupervisorDecision(
                action=parsed["action"],
                reasoning=str(parsed.get("reasoning") or "Supervisor 판단"),
                goal=str(parsed.get("goal") or rt.req.prompt),
                targetOutlinePath=parsed.get("targetOutlinePath") or target_ol,
                fullReadRequired=bool(parsed.get("fullReadRequired", full_read_hint)),
                nextAfter=next_after,
                finalResponse=str(parsed.get("finalResponse") or ""),
            )
        if history:
            return SupervisorDecision(action="finish", reasoning="Supervisor 파싱 폴백(이력 존재)", finalResponse=res.text)
        return _emergency_fallback_decision(rt.req)


class AcpResourceAgent(BaseAgent):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    _rt: _RuntimeHolder = PrivateAttr()

    def __init__(self, rt: _RuntimeHolder) -> None:
        super().__init__(name="resource_agent", description="볼트 탐색 · PDF bbox · 지식 덱 · 비파괴 마킹 전담 ACP 에이전트")
        self._rt = rt

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        rt = self._rt
        decision = SupervisorDecision.model_validate(ctx.session.state.get("current_decision") or {})
        if decision.action != "delegate_resource" or rt.cancel_event.is_set():
            yield _adk_event(self.name, "[resource-agent] 건너뜀")
            return

        history: list[dict[str, Any]] = list(ctx.session.state.get("specialist_history") or [])
        nudge_prompt = ""
        last_hres: Optional[HandoffResult] = None
        reads_after = rt.store.get_read_paths(rt.req.sessionId)

        for attempt in range(2):
            if rt.cancel_event.is_set():
                break
            rt.handoff_count += 1
            handoff = HandoffPacket(
                parentRunId=rt.run_id,
                sessionId=rt.req.sessionId,
                targetAgentId="resource-agent",
                goal=nudge_prompt or decision.goal or rt.req.prompt,
                readPathsSnapshot=rt.store.get_read_paths(rt.req.sessionId),
                permissionMode=rt.req.permissionMode,
            )
            rt.emit_trace({"kind": "handoff_start", "agentId": "resource-agent", "handoffId": handoff.handoffId, "goal": handoff.goal[:200]})
            rt.emit_effect(KernelEffect(type="run.progress", payload={"runId": rt.run_id, "phase": "resource-investigation", "agentId": "resource-agent"}))

            skill_parts = [load_skill("resource_investigation")]
            if rt.req.hasKnowledgeDecks:
                skill_parts.append(load_skill("knowledge_deck_reader"))
            sys_prompt = (
                "너는 `resource-agent` (볼트 리소스·PDF·지식 덱 조사 전담 에이전트)다.\n"
                "허용된 MCP 도구(vibe-resource: ws_*, read_file, ws_read_pdf, res_mark_*)만 사용하라.\n"
                "절대 .outline 파일을 직접 수정하지 말고, 확인된 사실과 정확한 출처(<<resource: 경로 #앵커 | 발췌>>)만 간결하게 보고하라.\n\n"
                + "\n\n".join(skill_parts)
            )

            context_lines = [
                f"[작업 지시] {handoff.goal}",
                f"[볼트 루트] {rt.req.vaultRoot}",
                f"[활성 파일] {rt.req.activePath or '없음'}",
                f"[열린 PDF/이미지 뷰어] {rt.req.activeResourceViewer.model_dump() if rt.req.activeResourceViewer else '없음'}",
                f"[권한 모드] {rt.req.permissionMode}",
                f"[현재 세션 readPaths] {handoff.readPathsSnapshot}",
            ]
            if rt.req.contextRefs:
                context_lines.append("[사용자 첨부 컨텍스트] " + json.dumps([c.model_dump() for c in rt.req.contextRefs], ensure_ascii=False))
            if history:
                context_lines.append(f"[선행 스텝 결과 참고]\n{_format_history_for_prompt(history)}")

            mcp_spec = build_domain_mcp_spec(
                "resource",
                rt.store.state_dir,
                rt.req.sessionId,
                include_kdeck=rt.req.hasKnowledgeDecks,
            )

            def _on_acp_ev(ev: dict[str, Any]) -> None:
                if ev.get("type") == "tool_call":
                    rt.emit_trace({"kind": "mcp_tool", "agentId": "resource-agent", "tool": ev["tool"]})
                    rt.flush_new_effects()

            reads_before = set(rt.store.get_read_paths(rt.req.sessionId))
            res: AcpTurnResult = await run_acp_turn(
                rt.pool,
                prompt="\n\n".join(context_lines),
                model=rt.req.model,
                sandbox_dir=rt.sandbox_dir,
                mcp_servers=mcp_spec,
                system_prompt=sys_prompt,
                additional_directories=[rt.req.vaultRoot],
                cancel_event=rt.cancel_event,
                on_event=_on_acp_ev,
                timeout_sec=float(handoff.budget.timeoutSec),
            )
            rt.total_tool_calls += len(res.tool_calls)
            new_effects = rt.flush_new_effects()
            reads_after = rt.store.get_read_paths(rt.req.sessionId)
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
            last_hres = hres
            rt.emit_trace({
                "kind": "handoff_done",
                "agentId": "resource-agent",
                "handoffId": handoff.handoffId,
                "status": hres.status,
                "durationMs": res.duration_ms,
                "toolCount": len(res.tool_calls),
                "readPathsDelta": read_delta,
            })
            history = [*history, {**hres.model_dump(), "goal": handoff.goal}]

            # 전수 조사 커버리지 보완 게이트 (최대 1회 보완 — 바깥 LoopAgent escalate 누출 방지)
            if attempt == 0 and decision.fullReadRequired and not rt.cancel_event.is_set():
                cov = ResourceDriver(rt.store, rt.req.sessionId).ws_coverage()
                unread = list((cov.data or {}).get("unread") or [])
                if unread:
                    rt.coverage_nudges += 1
                    nudge_prompt = (
                        f"[작업 공간 확인] 전수 확인 요청인데 아직 읽지 않은 고유 파일 {len(unread)}건이 남았습니다: {', '.join(unread[:10])}\n"
                        "요청 범위에 해당하는 파일을 read_file 또는 ws_read_pdf 로 읽고 앞선 조사 결과를 보완하라. "
                        "요청 범위 밖이면 '나머지는 요청 범위 밖'이라고 명시하라."
                    )
                    rt.emit_trace({"kind": "coverage_nudge", "nudge": 1, "unreadCount": len(unread)})
                    continue
            break

        if last_hres is None:
            yield _adk_event(self.name, "[resource-agent] 취소됨")
            return
        yield _adk_event(
            self.name,
            last_hres.summaryForLead,
            state_delta={
                "resource_result": last_hres.model_dump(),
                "last_result": last_hres.model_dump(),
                "specialist_history": history,
                "read_paths": reads_after,
            },
        )


class AcpCoverageGateAgent(BaseAgent):
    """Spec-Kit Feature 002 커버리지 재확인 게이트 (LoopAgent max_iterations=2)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    _rt: _RuntimeHolder = PrivateAttr()

    def __init__(self, rt: _RuntimeHolder) -> None:
        super().__init__(name="coverage_gate", description="전수 읽기 커버리지 검증 및 최대 2회 보완 유도")
        self._rt = rt

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        rt = self._rt
        decision = SupervisorDecision.model_validate(ctx.session.state.get("current_decision") or {})
        nudge_count = int(ctx.session.state.get("coverage_nudge_count") or 0)
        if not decision.fullReadRequired or decision.action != "delegate_resource" or rt.cancel_event.is_set():
            yield _adk_event(self.name, "[coverage-gate] 통과", escalate=True)
            return

        cov = ResourceDriver(rt.store, rt.req.sessionId).ws_coverage()
        unread = list((cov.data or {}).get("unread") or [])
        if not unread or nudge_count >= 1:
            yield _adk_event(self.name, f"[coverage-gate] 종료 (미열람 {len(unread)}건)", escalate=True)
            return

        rt.coverage_nudges += 1
        nudge_msg = (
            f"[작업 공간 확인] 전수 확인 요청인데 아직 읽지 않은 고유 파일 {len(unread)}건이 남았습니다: {', '.join(unread[:10])}\n"
            "요청 범위에 해당하는 파일을 read_file 또는 ws_read_pdf 로 읽고 앞선 조사 결과를 보완하라. "
            "요청 범위 밖이면 '나머지는 요청 범위 밖'이라고 명시하라."
        )
        rt.emit_trace({"kind": "coverage_nudge", "nudge": nudge_count + 1, "unreadCount": len(unread)})
        yield _adk_event(
            self.name,
            f"[coverage-gate] 미열람 {len(unread)}건 보완 재촉 ({nudge_count + 1}/2)",
            state_delta={"coverage_nudge_count": nudge_count + 1, "coverage_nudge_prompt": nudge_msg},
            escalate=False,
        )


class AcpOutlineAgent(BaseAgent):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    _rt: _RuntimeHolder = PrivateAttr()

    def __init__(self, rt: _RuntimeHolder) -> None:
        super().__init__(name="outline_agent", description="순수 .outline 탐색 · Staged 11종 패치 · H01~H15 린트 전담 ACP 에이전트")
        self._rt = rt

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        rt = self._rt
        decision = SupervisorDecision.model_validate(ctx.session.state.get("current_decision") or {})
        if decision.action != "delegate_outline" or rt.cancel_event.is_set():
            yield _adk_event(self.name, "[outline-agent] 건너뜀")
            return

        rt.handoff_count += 1
        history: list[dict[str, Any]] = list(ctx.session.state.get("specialist_history") or [])
        read_paths = rt.store.get_read_paths(rt.req.sessionId)
        handoff = HandoffPacket(
            parentRunId=rt.run_id,
            sessionId=rt.req.sessionId,
            targetAgentId="outline-agent",
            goal=decision.goal or rt.req.prompt,
            readPathsSnapshot=read_paths,
            permissionMode=rt.req.permissionMode,
        )
        rt.emit_trace({"kind": "handoff_start", "agentId": "outline-agent", "handoffId": handoff.handoffId, "readPathsCount": len(read_paths)})
        rt.emit_effect(KernelEffect(type="run.progress", payload={"runId": rt.run_id, "phase": "outline-authoring", "agentId": "outline-agent"}))

        sys_prompt = (
            "너는 `outline-agent` (.outline 전용 편집 에이전트)다.\n"
            "허용된 MCP 도구(vibe-outline: ol_map, ol_read, ol_find, ol_create, ol_propose_patch, ol_attach_resource)만 사용하라.\n"
            "반드시 먼저 ol_map 또는 ol_read 로 대상 파일의 최신 baseHash 와 nodeId 를 확인한 뒤 ol_propose_patch 로 Staged 변경안을 제출하라.\n"
            "린트 오류(H01~H15)가 반환되면 에러 메시지를 읽고 즉시 교정해 재제출하라.\n\n"
            + load_skill("outline_authoring")
        )

        prompt_parts = [
            f"[작업 지시] {handoff.goal}",
            f"[대상 .outline 경로] {decision.targetOutlinePath or _default_target_outline(rt.req) or '볼트 내 .outline 확인 필요'}",
            f"[outlineScope 잠금] {rt.req.outlineScope.model_dump() if rt.req.outlineScope else '없음'}",
            f"[권한 모드] {rt.req.permissionMode}",
            f"[세션 열람 완료 원천(readPaths — H15 통과 가능)] {read_paths}",
        ]
        if rt.req.contextRefs:
            prompt_parts.append("[사용자 첨부 컨텍스트] " + json.dumps([c.model_dump() for c in rt.req.contextRefs], ensure_ascii=False))
        if history:
            prompt_parts.append(f"[선행 스텝 조사/실행 결과]\n{_format_history_for_prompt(history)}")

        mcp_spec = build_domain_mcp_spec("outline", rt.store.state_dir, rt.req.sessionId)

        def _on_acp_ev(ev: dict[str, Any]) -> None:
            if ev.get("type") == "tool_call":
                tool_info = ev["tool"]
                raw_out = str(tool_info.get("rawOutput") or "")
                if any(f"H{i:02d}(" in raw_out for i in range(1, 16)):
                    rt.lint_blocks += 1
                rt.emit_trace({"kind": "mcp_tool", "agentId": "outline-agent", "tool": tool_info})
                rt.flush_new_effects()

        res: AcpTurnResult = await run_acp_turn(
            rt.pool,
            prompt="\n\n".join(prompt_parts),
            model=rt.req.model,
            sandbox_dir=rt.sandbox_dir,
            mcp_servers=mcp_spec,
            system_prompt=sys_prompt,
            additional_directories=[rt.req.vaultRoot],
            cancel_event=rt.cancel_event,
            on_event=_on_acp_ev,
            timeout_sec=float(handoff.budget.timeoutSec),
        )
        rt.total_tool_calls += len(res.tool_calls)
        new_effects = rt.flush_new_effects()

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
        rt.emit_trace({
            "kind": "handoff_done",
            "agentId": "outline-agent",
            "handoffId": handoff.handoffId,
            "status": hres.status,
            "durationMs": res.duration_ms,
            "toolCount": len(res.tool_calls),
        })
        next_history = [*history, {**hres.model_dump(), "goal": handoff.goal}]
        yield _adk_event(
            self.name,
            hres.summaryForLead,
            state_delta={
                "outline_result": hres.model_dump(),
                "last_result": hres.model_dump(),
                "specialist_history": next_history,
            },
        )


class AcpStepCompletionAgent(BaseAgent):
    """단일 완료(`nextAfter == "finish"`)면 즉시 루프 종료, 아니면 Supervisor로 복귀."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    _rt: _RuntimeHolder = PrivateAttr()

    def __init__(self, rt: _RuntimeHolder) -> None:
        super().__init__(name="step_completion_gate", description="스텝 종료 또는 Supervisor 재계획 분기")
        self._rt = rt

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        rt = self._rt
        if rt.cancel_event.is_set():
            yield _adk_event(self.name, "[loop] 취소됨", escalate=True)
            return
        decision = SupervisorDecision.model_validate(ctx.session.state.get("current_decision") or {})
        last_res = ctx.session.state.get("last_result") or {}
        if decision.action == "finish":
            yield _adk_event(self.name, "[loop] 완료", escalate=True)
            return
        if decision.nextAfter == "finish" and last_res.get("status") == "done":
            yield _adk_event(self.name, "[loop] 최종 스텝 완료 — 즉시 반환", escalate=True)
            return
        yield _adk_event(self.name, "[loop] Supervisor 재계획으로 복귀", escalate=False)


async def run_adk_orchestration(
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
    """실제 Google ADK `Runner` + 중첩 `LoopAgent` (동적 Supervisor Lead)로 전체 실행을 구동한다."""
    started = time.monotonic()
    store.init_run(req)
    rt = _RuntimeHolder(
        pool=pool,
        store=store,
        req=req,
        run_id=run_id,
        sandbox_dir=sandbox_dir,
        cancel_event=cancel_event,
        emit_trace=emit_trace,
        emit_effect=emit_effect,
        use_llm_router=use_llm_router,
    )

    root_agent = LoopAgent(
        name="vibe_adk_supervisor_loop",
        max_iterations=MAX_SUPERVISOR_STEPS,
        sub_agents=[
            AcpSupervisorLeadAgent(rt),
            AcpResourceAgent(rt),
            AcpOutlineAgent(rt),
            AcpStepCompletionAgent(rt),
        ],
    )

    session_service = InMemorySessionService()
    adk_sess = await session_service.create_session(
        app_name="vibe_google_adk",
        user_id="v3_user",
        session_id=f"{req.sessionId}_{run_id}",
    )
    runner = Runner(agent=root_agent, app_name="vibe_google_adk", session_service=session_service)

    user_msg = types.Content(role="user", parts=[types.Part(text=req.prompt)])
    async for _ev in runner.run_async(user_id="v3_user", session_id=adk_sess.id, new_message=user_msg):
        if cancel_event.is_set():
            break

    final_sess = await session_service.get_session(
        app_name="vibe_google_adk",
        user_id="v3_user",
        session_id=adk_sess.id,
    )
    state = final_sess.state if final_sess else {}
    history: list[dict[str, Any]] = list(state.get("specialist_history") or [])
    final_response = str(state.get("final_response") or "").strip()
    pattern = _derive_route_pattern(history, req.forceRoute)

    if final_response:
        final_text = final_response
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

    last_dec = SupervisorDecision.model_validate(state.get("current_decision") or {})
    plan = RoutePlan(
        pattern=pattern,  # type: ignore[arg-type]
        reasoning=last_dec.reasoning or f"Supervisor {len(history)}스텝 완료",
        targetOutlinePath=last_dec.targetOutlinePath or _default_target_outline(req),
        fullReadRequired=last_dec.fullReadRequired,
    )
    duration_ms = int((time.monotonic() - started) * 1000)
    read_paths = store.get_read_paths(req.sessionId)
    metrics = RunMetrics(
        engine="google-adk",
        model=req.model,
        routePattern=plan.pattern,
        durationMs=duration_ms,
        toolCallCount=rt.total_tool_calls,
        handoffCount=rt.handoff_count,
        readPathCount=len(read_paths),
        effectCount=store.effect_count(req.sessionId),
        lintBlocks=rt.lint_blocks,
        coverageNudges=rt.coverage_nudges,
    )
    return {
        "runId": run_id,
        "sessionId": req.sessionId,
        "text": final_text,
        "routePlan": plan.model_dump(),
        "readPaths": read_paths,
        "metrics": metrics.model_dump(),
    }
