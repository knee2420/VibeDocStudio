"""Spec-Kit 공용 커널 계약 (Feature 001~003 단일 정본).

모든 에이전트·드라이버·SSE 브로커·테스트가 공유하는 Pydantic v2 모델과
파일 기반 세션 상태 저장소(SessionStateStore)를 정의한다.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

# --- 1. 공간 좌표 · 근거 · 컨텍스트 --------------------------------------------


class SpatialAnchor(BaseModel):
    surface: Literal["outline", "markdown", "pdf", "image", "base", "explorer"] = "explorer"
    path: str
    itemIds: list[str] = Field(default_factory=list)
    page: Optional[int] = None
    bbox: Optional[list[float]] = None
    lines: Optional[list[int]] = None
    baseHash: Optional[str] = None


class EvidenceAnchor(BaseModel):
    page: Optional[int] = None
    bbox: Optional[list[float]] = None
    lines: Optional[list[int]] = None
    nodeId: Optional[str] = None
    heading: Optional[str] = None
    blockId: Optional[str] = None
    cardId: Optional[str] = None


class EvidenceRef(BaseModel):
    evidenceId: str = Field(default_factory=lambda: f"ev_{uuid.uuid4().hex[:6]}")
    sourceKind: Literal["pdf", "text", "vclip", "url", "outline", "image", "kcard"] = "text"
    target: str
    anchor: EvidenceAnchor = Field(default_factory=EvidenceAnchor)
    quote: str = ""
    verifiedRead: bool = False
    rawTag: str = ""

    def format_raw_tag(self) -> str:
        if self.rawTag:
            return self.rawTag
        parts = [self.target]
        if self.anchor.page is not None:
            parts.append(f"#p{self.anchor.page}")
        if self.anchor.bbox and len(self.anchor.bbox) == 4:
            coords = ",".join(str(int(round(v))) for v in self.anchor.bbox)
            parts.append(f"#bbox({coords})")
        if self.anchor.lines and len(self.anchor.lines) == 2:
            parts.append(f"#L{self.anchor.lines[0]}-L{self.anchor.lines[1]}")
        if self.anchor.nodeId:
            parts.append(f"#node:{self.anchor.nodeId}")
        if self.anchor.heading:
            parts.append(f"#heading:{self.anchor.heading}")
        if self.anchor.blockId:
            parts.append(f"#block:{self.anchor.blockId}")
        addr = " ".join(parts)
        safe_quote = self.quote.replace(">>", "").replace(">", "").strip()
        return f"<<resource: {addr} | {safe_quote}>>" if safe_quote else f"<<resource: {addr}>>"


class ContextRef(BaseModel):
    kind: Literal["file", "bullet", "region", "deck", "url"] = "file"
    handle: Optional[str] = None
    label: Optional[str] = None
    role: Literal["target", "reference"] = "reference"
    access: Literal["read", "write"] = "read"
    anchor: SpatialAnchor


# --- 2. KernelEffect 5종 · 검증 이슈 ------------------------------------------


class ValidationIssue(BaseModel):
    level: Literal["error", "warning"] = "warning"
    code: str
    message: str


class KernelEffect(BaseModel):
    type: Literal[
        "artifact.mutated",
        "proposal.staged",
        "entity.focus",
        "validation.report",
        "run.progress",
    ]
    payload: dict[str, Any] = Field(default_factory=dict)
    timestamp: float = Field(default_factory=time.time)


class ToolDualOutput(BaseModel):
    for_llm: str
    ok: bool = True
    error_code: Optional[str] = None
    warnings: list[ValidationIssue] = Field(default_factory=list)
    read_paths_delta: list[str] = Field(default_factory=list)
    effects: list[KernelEffect] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)


# --- 3. 오케스트레이션 · A2A Handoff 계약 -------------------------------------


class HandoffBudget(BaseModel):
    maxRounds: int = 8
    maxTokens: int = 32000
    timeoutSec: int = 120


class RoutePlan(BaseModel):
    pattern: Literal[
        "direct_chat",
        "direct_resource",
        "direct_outline",
        "sequential_resource_to_outline",
        "parallel_resource",
        "supervisor_dynamic",
    ] = "supervisor_dynamic"
    reasoning: str = ""
    resourceGoal: str = ""
    outlineGoal: str = ""
    targetOutlinePath: Optional[str] = None
    parallelSlices: list[str] = Field(default_factory=list)
    fullReadRequired: bool = False


class SupervisorDecision(BaseModel):
    action: Literal["delegate_resource", "delegate_outline", "finish"] = "finish"
    reasoning: str = ""
    goal: str = ""
    targetOutlinePath: Optional[str] = None
    fullReadRequired: bool = False
    nextAfter: Literal["finish", "replan"] = "finish"
    finalResponse: str = ""


class HandoffPacket(BaseModel):
    handoffId: str = Field(default_factory=lambda: f"hf_{uuid.uuid4().hex[:8]}")
    parentRunId: str
    sessionId: str
    targetAgentId: str
    goal: str
    scopeAnchors: list[SpatialAnchor] = Field(default_factory=list)
    inputEvidence: list[EvidenceRef] = Field(default_factory=list)
    contextRefs: list[ContextRef] = Field(default_factory=list)
    readPathsSnapshot: list[str] = Field(default_factory=list)
    permissionMode: Literal["ask", "auto-stage", "plan"] = "auto-stage"
    budget: HandoffBudget = Field(default_factory=HandoffBudget)


class HandoffResult(BaseModel):
    handoffId: str
    agentId: str
    status: Literal["done", "partial", "failed", "canceled"] = "done"
    summaryForLead: str = ""
    evidenceRefs: list[EvidenceRef] = Field(default_factory=list)
    artifactAnchors: list[SpatialAnchor] = Field(default_factory=list)
    readPathsDelta: list[str] = Field(default_factory=list)
    effects: list[KernelEffect] = Field(default_factory=list)
    warnings: list[ValidationIssue] = Field(default_factory=list)
    toolCalls: list[dict[str, Any]] = Field(default_factory=list)
    durationMs: int = 0
    rawText: str = ""


# --- 4. UI ↔ 서버 실행 요청 / 승인 / 지표 -------------------------------------


class OutlineScope(BaseModel):
    path: str
    allowedNodeIds: list[str] = Field(default_factory=list)
    active: bool = True


class ActiveViewerState(BaseModel):
    path: str
    activePage: Optional[int] = None


class RunRequest(BaseModel):
    sessionId: str = Field(default_factory=lambda: f"sess_{uuid.uuid4().hex[:8]}")
    prompt: str
    vaultRoot: str
    activePath: Optional[str] = None
    model: str = "gemini-4-hydrogen-medium"
    permissionMode: Literal["ask", "auto-stage", "plan"] = "auto-stage"
    outlineScope: Optional[OutlineScope] = None
    activeResourceViewer: Optional[ActiveViewerState] = None
    contextRefs: list[ContextRef] = Field(default_factory=list)
    hasKnowledgeDecks: bool = False
    forceRoute: Optional[Literal["auto", "resource", "outline", "resource_to_outline"]] = "auto"


class ProposalDecisionRequest(BaseModel):
    sessionId: str
    decision: Literal["approved", "rejected"]
    comment: str = ""


class StagedProposal(BaseModel):
    proposalId: str = Field(default_factory=lambda: f"prop_{uuid.uuid4().hex[:8]}")
    sessionId: str
    path: str
    baseHash: str
    summary: str
    ops: list[dict[str, Any]] = Field(default_factory=list)
    previewText: str = ""
    status: Literal["proposed", "approved", "rejected", "applied", "conflict"] = "proposed"
    createdAt: float = Field(default_factory=time.time)
    warnings: list[ValidationIssue] = Field(default_factory=list)


class UndoBatch(BaseModel):
    batchId: str = Field(default_factory=lambda: f"batch_{uuid.uuid4().hex[:8]}")
    path: str
    previousContent: Optional[str] = None  # None이면 신규 생성 파일 삭제
    createdAt: float = Field(default_factory=time.time)


class RunMetrics(BaseModel):
    engine: str
    model: str
    routePattern: str
    durationMs: int = 0
    toolCallCount: int = 0
    handoffCount: int = 0
    readPathCount: int = 0
    effectCount: int = 0
    lintBlocks: int = 0
    coverageNudges: int = 0


# --- 5. 세션 상태 저장소 (프로세스 경계 · MCP 서브프로세스 공용) ---------------


class SessionStateStore:
    """세션별 RuntimeContext · readPaths · StagedProposal · KernelEffect 저널을 파일로 공유한다.

    `agy acp` 가 띄우는 도메인별 MCP 서브프로세스(`mcp-resource`, `mcp-outline`)가
    동일 세션의 `readPaths` 를 실시간 공유(H15 연동)하고 `KernelEffect` 를
    SSE 브로커로 버블링할 수 있게 한다.
    """

    def __init__(self, state_dir: Path | str) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _session_dir(self, session_id: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in (session_id or "default"))
        d = self.state_dir / safe
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _state_path(self, session_id: str) -> Path:
        return self._session_dir(session_id) / "state.json"

    def _effects_path(self, session_id: str) -> Path:
        return self._session_dir(session_id) / "effects.jsonl"

    def load(self, session_id: str) -> dict[str, Any]:
        p = self._state_path(session_id)
        if not p.exists():
            return {
                "sessionId": session_id,
                "vaultRoot": "",
                "activePath": None,
                "permissionMode": "auto-stage",
                "outlineScope": None,
                "activeResourceViewer": None,
                "hasKnowledgeDecks": False,
                "readPaths": [],
                "readDetails": {},
                "proposals": {},
                "undoBatches": {},
            }
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {
                "sessionId": session_id,
                "vaultRoot": "",
                "readPaths": [],
                "readDetails": {},
                "proposals": {},
                "undoBatches": {},
            }

    def save(self, session_id: str, data: dict[str, Any]) -> None:
        with self._lock:
            p = self._state_path(session_id)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, p)

    def init_run(self, req: RunRequest) -> dict[str, Any]:
        st = self.load(req.sessionId)
        st["vaultRoot"] = str(Path(req.vaultRoot).resolve()) if req.vaultRoot else st.get("vaultRoot", "")
        st["activePath"] = req.activePath
        st["permissionMode"] = req.permissionMode
        st["outlineScope"] = req.outlineScope.model_dump() if req.outlineScope else None
        st["activeResourceViewer"] = req.activeResourceViewer.model_dump() if req.activeResourceViewer else None
        st["hasKnowledgeDecks"] = req.hasKnowledgeDecks
        self.save(req.sessionId, st)
        return st

    def record_read(self, session_id: str, rel_path: str, detail: Optional[str] = None) -> list[str]:
        norm = rel_path.replace("\\", "/").strip("/")
        if not norm:
            return []
        st = self.load(session_id)
        paths: list[str] = list(st.get("readPaths") or [])
        if norm not in paths:
            paths.append(norm)
        st["readPaths"] = paths
        if detail:
            details: dict[str, list[str]] = dict(st.get("readDetails") or {})
            entries = list(details.get(norm) or [])
            if detail not in entries:
                entries.append(detail)
            details[norm] = entries
            st["readDetails"] = details
        self.save(session_id, st)
        return [norm]

    def merge_read_paths(self, session_id: str, new_paths: list[str]) -> list[str]:
        st = self.load(session_id)
        paths: list[str] = list(st.get("readPaths") or [])
        added: list[str] = []
        for raw in new_paths:
            norm = raw.replace("\\", "/").strip("/")
            if norm and norm not in paths:
                paths.append(norm)
                added.append(norm)
        if added:
            st["readPaths"] = paths
            self.save(session_id, st)
        return added

    def get_read_paths(self, session_id: str) -> list[str]:
        return list(self.load(session_id).get("readPaths") or [])

    def append_effect(self, session_id: str, effect: KernelEffect) -> None:
        with self._lock:
            ep = self._effects_path(session_id)
            with ep.open("a", encoding="utf-8") as f:
                f.write(effect.model_dump_json() + "\n")

    def read_effects_since(self, session_id: str, offset: int) -> tuple[list[KernelEffect], int]:
        ep = self._effects_path(session_id)
        if not ep.exists():
            return [], offset
        lines = ep.read_text(encoding="utf-8").splitlines()
        new_lines = lines[offset:]
        effects: list[KernelEffect] = []
        for line in new_lines:
            if not line.strip():
                continue
            try:
                effects.append(KernelEffect.model_validate_json(line))
            except Exception:
                continue
        return effects, len(lines)

    def effect_count(self, session_id: str) -> int:
        ep = self._effects_path(session_id)
        if not ep.exists():
            return 0
        return len(ep.read_text(encoding="utf-8").splitlines())

    def save_proposal(self, session_id: str, prop: StagedProposal) -> None:
        st = self.load(session_id)
        props = dict(st.get("proposals") or {})
        props[prop.proposalId] = prop.model_dump()
        st["proposals"] = props
        self.save(session_id, st)

    def get_proposal(self, session_id: str, proposal_id: str) -> Optional[StagedProposal]:
        st = self.load(session_id)
        raw = (st.get("proposals") or {}).get(proposal_id)
        return StagedProposal.model_validate(raw) if raw else None

    def save_undo_batch(self, session_id: str, batch: UndoBatch) -> None:
        st = self.load(session_id)
        batches = dict(st.get("undoBatches") or {})
        batches[batch.batchId] = batch.model_dump()
        st["undoBatches"] = batches
        self.save(session_id, st)

    def get_undo_batch(self, session_id: str, batch_id: str) -> Optional[UndoBatch]:
        st = self.load(session_id)
        raw = (st.get("undoBatches") or {}).get(batch_id)
        return UndoBatch.model_validate(raw) if raw else None
