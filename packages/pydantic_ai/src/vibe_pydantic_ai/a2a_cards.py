"""A2A 표준 Agent Card 레지스트리 (Spec-Kit Feature 001 Contract)."""
from __future__ import annotations

from typing import Any


def build_agent_cards(base_url: str, engine_name: str) -> dict[str, dict[str, Any]]:
    return {
        "lead": {
            "name": f"vibe-lead-orchestrator ({engine_name})",
            "description": "의도 분류 · A2A 멀티 에이전트 오케스트레이션(직행/순차/병렬) · KernelEffect 브로커.",
            "url": f"{base_url}/v3/runs",
            "version": "0.1.0",
            "capabilities": {"streaming": True, "pushNotifications": False, "stateTransitionHistory": True},
            "defaultInputModes": ["text/plain", "application/json"],
            "defaultOutputModes": ["text/plain", "application/json"],
            "skills": [
                {"id": "multi-agent-routing", "name": "Lead 오케스트레이션", "description": "resource/outline 전문 서브에이전트 라우팅 및 합류", "tags": ["orchestration", "a2a", "acp"]},
            ],
            "x-kernel": {"engine": engine_name, "transport": "agy-acp", "subagents": ["resource-agent", "outline-agent"]},
        },
        "resource-agent": {
            "name": "resource-agent",
            "description": "마운트된 볼트 문서·PDF·지식 덱을 전수 탐색·대조하여 검증된 EvidenceRef와 비파괴 화면 마킹을 생산한다.",
            "url": f"{base_url}/a2a/resource-agent",
            "version": "0.1.0",
            "capabilities": {"streaming": True, "pushNotifications": False, "stateTransitionHistory": True},
            "defaultInputModes": ["text/plain", "application/json"],
            "defaultOutputModes": ["text/plain", "application/json"],
            "skills": [
                {"id": "vault-investigation", "name": "볼트 · PDF 근거 탐색", "description": "군집 수집, 키워드 검색, PDF 페이지·bbox 추출 및 전수 커버리지 확인", "tags": ["resource", "pdf", "coverage", "evidence"]},
                {"id": "kdeck-deep-analysis", "name": "지식 덱 심층 분석 및 읽기 렌즈", "description": "kdeck/2 계층·교차축 분석 및 비파괴 영속 읽기 렌즈 마킹", "tags": ["kdeck", "lens", "marking"]},
            ],
            "x-kernel": {
                "attachTargets": ["vault", ".pdf", ".md", ".csv", ".vclip", "deck"],
                "riskCeiling": "read_plus_mark",
                "mcpServers": ["vibe-resource"],
                "defaultBudget": {"maxRounds": 8, "timeoutSec": 120},
            },
        },
        "outline-agent": {
            "name": "outline-agent",
            "description": ".outline JSON 트리의 압축 탐색, 11종 Staged 패치, H01~H15 린트 검증 및 근거·이미지 규격 보장을 전담한다.",
            "url": f"{base_url}/a2a/outline-agent",
            "version": "0.1.0",
            "capabilities": {"streaming": True, "pushNotifications": False, "stateTransitionHistory": True},
            "defaultInputModes": ["text/plain", "application/json"],
            "defaultOutputModes": ["text/plain", "application/json"],
            "skills": [
                {"id": "outline-tree-patch", "name": ".outline 구조화 편집", "description": "ol_map/ol_read 탐색 · 11종 TreePatchOp Staged 제안 · H01~H15 린트", "tags": ["outline", "staged", "lint"]},
            ],
            "x-kernel": {
                "attachTargets": [".outline"],
                "riskCeiling": "stage",
                "mcpServers": ["vibe-outline"],
                "defaultBudget": {"maxRounds": 6, "timeoutSec": 90},
            },
        },
    }
