"""도메인 격리 MCP stdio 서버 (agy acp `mcpServers` 전용).

각 전문 서브에이전트 세션(`resource` | `outline` | `kdeck`)에
자기 도메인 도구만 노출하고, SessionStateStore 를 통해
세션 `readPaths` 와 `KernelEffect` 를 실시간 공유한다.
"""
from __future__ import annotations

import argparse
import inspect
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any

from ..contracts import SessionStateStore, ToolDualOutput
from ..drivers.kdeck_ops import KdeckDriver
from ..drivers.outline_ops import OutlineDriver
from ..drivers.vault_ops import ResourceDriver

PROTOCOL_VERSION = "2025-06-18"

RESOURCE_TOOL_SPECS: list[dict[str, Any]] = [
    {"name": "read_file", "description": "볼트 내 텍스트 파일의 원문을 줄 번호와 함께 읽는다 (readPaths 자동 기록).", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}}, "required": ["path"]}},
    {"name": "ws_overview", "description": "마운트 볼트 전체 지도(군집 · 파일 수 · 주요 파일).", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "ws_collect", "description": "군집명 · glob · field=val 로 본 대상 고유 파일 목록을 확정한다.", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "offset": {"type": "integer"}}, "required": ["query"]}},
    {"name": "ws_tree", "description": "폴더 트리 조회.", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "depth": {"type": "integer"}}}},
    {"name": "ws_glob", "description": "파일명 패턴 탐색.", "inputSchema": {"type": "object", "properties": {"pattern": {"type": "string"}}, "required": ["pattern"]}},
    {"name": "ws_grep", "description": "텍스트 전체 검색 (후보 탐색용 — 근거 인용 전 read_file 필수).", "inputSchema": {"type": "object", "properties": {"pattern": {"type": "string"}, "regex": {"type": "boolean"}, "path": {"type": "string"}, "glob": {"type": "string"}}, "required": ["pattern"]}},
    {"name": "ws_outline", "description": "단일 파일 헤딩 목차와 줄 수 조회.", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "ws_links", "description": "단일 파일의 나가는 [[위키링크]] 와 백링크 조회.", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "ws_find", "description": "프론트매터 필드·값으로 파일 검색.", "inputSchema": {"type": "object", "properties": {"field": {"type": "string"}, "value": {"type": "string"}}, "required": ["field"]}},
    {"name": "ws_duplicates", "description": "내용 동일본 묶음 조회.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "ws_diff", "description": "두 텍스트 파일 차이 비교.", "inputSchema": {"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": "string"}}, "required": ["a", "b"]}},
    {"name": "ws_plan", "description": "절별 키워드로 후보 원천과 줄 범위 일괄 계획.", "inputSchema": {"type": "object", "properties": {"sections": {"type": "array", "items": {"type": "object"}}, "per": {"type": "integer"}}, "required": ["sections"]}},
    {"name": "ws_coverage", "description": "이 세션에서 읽은/미열람 고유 확정본 현황 확인.", "inputSchema": {"type": "object", "properties": {"folder": {"type": "string"}}}},
    {"name": "ws_images", "description": "볼트 이미지 목록 조회.", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "folder": {"type": "string"}}}},
    {"name": "ws_read_pdf", "description": "PDF 목차 · 페이지 본문 · 키워드 검색 · 0..1000 bbox 좌표 추출 (readPaths 자동 기록).", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "page": {"type": "integer"}, "pages": {"type": "string"}, "query": {"type": "string"}, "with_boxes": {"type": "boolean"}}, "required": ["path"]}},
    {"name": "res_mark_upsert", "description": "PDF/이미지 위에 비파괴 오버레이 마크 또는 영속 읽기 렌즈(.vibe/resource-marks.json)를 저장하고 포커스한다.", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "marks": {"type": "array", "items": {"type": "object"}}, "markSetId": {"type": "string"}, "title": {"type": "string"}, "mode": {"type": "string"}, "focusIndex": {"type": "integer"}}, "required": ["marks"]}},
    {"name": "res_mark_clear", "description": "PDF/이미지 AI 마크 또는 지정 markSetId 렌즈를 제거한다 (사용자 수동 마크 보존).", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "markSetId": {"type": "string"}}}},
]

OUTLINE_TOOL_SPECS: list[dict[str, Any]] = [
    {"name": "ol_map", "description": ".outline 압축 계층 지도와 baseHash 조회.", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "maxDepth": {"type": "integer"}, "maxNodes": {"type": "integer"}}, "required": ["path"]}},
    {"name": "ol_read", "description": ".outline 특정 노드 서브트리와 baseHash 조회.", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "nodeId": {"type": "string"}, "depth": {"type": "integer"}, "maxNodes": {"type": "integer"}}, "required": ["path"]}},
    {"name": "ol_find", "description": ".outline 내 키워드 일치 노드 검색.", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "query": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["path", "query"]}},
    {"name": "ol_create", "description": "신규 .outline 파일 생성 (outlineScope 활성 시 H04 차단).", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "title": {"type": "string"}, "items": {"type": "array", "items": {"type": "object"}}}, "required": ["path", "title", "items"]}},
    {"name": "ol_propose_patch", "description": "11종 TreePatchOp 변경안을 H01~H15 린트 검증 후 Staged 제안으로 제출 (승인 전 원본 무변경).", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "baseHash": {"type": "string"}, "ops": {"type": "array", "items": {"type": "object"}}, "summary": {"type": "string"}}, "required": ["path", "baseHash", "ops"]}},
    {"name": "ol_attach_resource", "description": ".outline 노드에 근거 태그(mode=resource) 또는 네이티브 이미지(mode=file)를 Staged 제안으로 첨부.", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "baseHash": {"type": "string"}, "targetId": {"type": "string"}, "resourceTarget": {"type": "string"}, "mode": {"type": "string"}, "anchor": {"type": "string"}, "quote": {"type": "string"}}, "required": ["path", "baseHash", "targetId", "resourceTarget"]}},
]

KDECK_TOOL_SPECS: list[dict[str, Any]] = [
    {"name": "knowledge_synthesis", "description": "지식 덱 전체 종합 지도(가로축 · 결손/상충).", "inputSchema": {"type": "object", "properties": {"deckId": {"type": "string"}}}},
    {"name": "knowledge_toc", "description": "지식 덱 L1~L3 계층 목차.", "inputSchema": {"type": "object", "properties": {"deckId": {"type": "string"}, "sectionId": {"type": "string"}, "maxLevel": {"type": "integer"}}}},
    {"name": "knowledge_lookup", "description": "의미 기반 지식 카드 후보 검색.", "inputSchema": {"type": "object", "properties": {"deckId": {"type": "string"}, "query": {"type": "string"}}, "required": ["query"]}},
    {"name": "knowledge_grep", "description": "지식 덱 원문 용어 검색.", "inputSchema": {"type": "object", "properties": {"deckId": {"type": "string"}, "pattern": {"type": "string"}, "regex": {"type": "boolean"}, "sectionId": {"type": "string"}}, "required": ["pattern"]}},
    {"name": "knowledge_section", "description": "섹션 카드 목록 조회.", "inputSchema": {"type": "object", "properties": {"deckId": {"type": "string"}, "sectionId": {"type": "string"}}, "required": ["sectionId"]}},
    {"name": "knowledge_cards", "description": "카드 최대 6장 상세 조회.", "inputSchema": {"type": "object", "properties": {"deckId": {"type": "string"}, "cardIds": {"type": "array", "items": {"type": "string"}}}, "required": ["cardIds"]}},
    {"name": "knowledge_assets", "description": "표·그림·코드 자산 목록 조회.", "inputSchema": {"type": "object", "properties": {"deckId": {"type": "string"}, "kind": {"type": "string"}, "query": {"type": "string"}}}},
    {"name": "knowledge_locate", "description": "PDF (page, bbox) 좌표를 계층·L5 블록·카드로 역매핑.", "inputSchema": {"type": "object", "properties": {"deckId": {"type": "string"}, "page": {"type": "integer"}, "bbox": {"type": "array", "items": {"type": "number"}}}, "required": ["page"]}},
    {"name": "knowledge_filter_blocks", "description": "읽기 렌즈용 L5 블록 및 (page, bbox) 일괄 추출.", "inputSchema": {"type": "object", "properties": {"deckId": {"type": "string"}, "nodeIds": {"type": "array", "items": {"type": "string"}}, "roles": {"type": "array", "items": {"type": "string"}}, "query": {"type": "string"}, "limit": {"type": "integer"}}}},
    {"name": "knowledge_source", "description": "카드 원문 조각 정밀 확인 (readPaths 기록).", "inputSchema": {"type": "object", "properties": {"deckId": {"type": "string"}, "cardId": {"type": "string"}}, "required": ["cardId"]}},
]


class DomainMcpServer:
    def __init__(self, domain: str, state_dir: str, session_id: str, include_kdeck: bool = False) -> None:
        self.domain = domain
        self.store = SessionStateStore(Path(state_dir))
        self.session_id = session_id
        self.include_kdeck = include_kdeck
        self.res_driver = ResourceDriver(self.store, session_id)
        self.ol_driver = OutlineDriver(self.store, session_id)
        self.kd_driver = KdeckDriver(self.store, session_id)

    def tool_specs(self) -> list[dict[str, Any]]:
        st = self.store.load(self.session_id)
        plan_mode = st.get("permissionMode") == "plan"
        specs: list[dict[str, Any]] = []
        if self.domain == "resource":
            specs.extend(RESOURCE_TOOL_SPECS)
            if self.include_kdeck or st.get("hasKnowledgeDecks"):
                specs.extend(KDECK_TOOL_SPECS)
        elif self.domain == "outline":
            specs.extend(OUTLINE_TOOL_SPECS)
        elif self.domain == "kdeck":
            specs.extend(KDECK_TOOL_SPECS)
        if plan_mode:
            write_names = {"res_mark_upsert", "res_mark_clear", "ol_create", "ol_propose_patch", "ol_attach_resource"}
            specs = [s for s in specs if s["name"] not in write_names]
        return specs

    def _invoke_safe(self, name: str, fn: Any, clean_args: dict[str, Any]) -> ToolDualOutput:
        # 모델이 자주 추측하는 동의어 인자를 정본 파라미터명으로 정규화
        if name == "ws_grep" and "pattern" not in clean_args and "query" in clean_args:
            clean_args["pattern"] = clean_args.pop("query")
        elif name == "ol_propose_patch" and "summary" not in clean_args:
            for alias in ("rationale", "reason", "description"):
                if alias in clean_args:
                    clean_args["summary"] = clean_args.pop(alias)
                    break
        elif name == "ol_read" and "nodeId" not in clean_args and "targetId" in clean_args:
            clean_args["nodeId"] = clean_args.pop("targetId")
        elif name == "ol_find" and "query" not in clean_args and "pattern" in clean_args:
            clean_args["query"] = clean_args.pop("pattern")

        sig = inspect.signature(fn)
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if not has_varkw:
            allowed = set(sig.parameters.keys())
            clean_args = {k: v for k, v in clean_args.items() if k in allowed}
        return fn(**clean_args)

    def dispatch(self, name: str, args: dict[str, Any]) -> ToolDualOutput:
        clean_args = dict(args or {})
        if name == "read_file":
            return self._invoke_safe(name, self.res_driver.read_file, clean_args)
        if name.startswith("ws_") or name.startswith("res_mark_"):
            fn = getattr(self.res_driver, name, None)
            if fn is None:
                return ToolDualOutput(for_llm=f"알 수 없는 resource 도구: {name}", ok=False, error_code="UNKNOWN_TOOL")
            return self._invoke_safe(name, fn, clean_args)
        if name.startswith("ol_"):
            fn = getattr(self.ol_driver, name, None)
            if fn is None:
                return ToolDualOutput(for_llm=f"알 수 없는 outline 도구: {name}", ok=False, error_code="UNKNOWN_TOOL")
            return self._invoke_safe(name, fn, clean_args)
        if name.startswith("knowledge_") or name.startswith("knowledge."):
            method = name.split("_", 1)[1] if "_" in name else name.split(".", 1)[1]
            fn = getattr(self.kd_driver, method, None)
            if fn is None:
                return ToolDualOutput(for_llm=f"알 수 없는 kdeck 도구: {name}", ok=False, error_code="UNKNOWN_TOOL")
            return self._invoke_safe(name, fn, clean_args)
        return ToolDualOutput(for_llm=f"도메인 '{self.domain}' 에서 허용되지 않은 도구: {name}", ok=False, error_code="DOMAIN_DENIED")


def _send(payload: dict[str, Any]) -> None:
    sys.stdout.buffer.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def serve_stdio(domain: str, state_dir: str, session_id: str, include_kdeck: bool = False) -> None:
    srv = DomainMcpServer(domain, state_dir, session_id, include_kdeck=include_kdeck)
    for raw_line in sys.stdin.buffer:
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        rid = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}
        if method == "initialize":
            _send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": f"vibe-mcp-{domain}", "version": "0.1.0"},
                },
            })
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": rid, "result": {"tools": srv.tool_specs()}})
        elif method == "tools/call":
            tname = str(params.get("name") or "")
            targs = params.get("arguments") or {}
            try:
                out = srv.dispatch(tname, targs)
                _send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "content": [{"type": "text", "text": out.for_llm}],
                        "isError": not out.ok,
                        "structuredContent": {
                            "ok": out.ok,
                            "errorCode": out.error_code,
                            "warnings": [w.model_dump() for w in out.warnings],
                            "readPathsDelta": out.read_paths_delta,
                            "effects": [e.model_dump() for e in out.effects],
                        },
                    },
                })
            except Exception as exc:
                _send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "content": [{"type": "text", "text": f"도구 오류 ({tname}): {exc}\n{traceback.format_exc()[-300:]}"}],
                        "isError": True,
                    },
                })
        elif rid is not None:
            _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Unknown method: {method}"}})


def main() -> None:
    parser = argparse.ArgumentParser(description="Vibe Domain MCP stdio server")
    parser.add_argument("--domain", required=True, choices=["resource", "outline", "kdeck"])
    parser.add_argument("--state-dir", default=os.environ.get("VIBE_STATE_DIR", ""))
    parser.add_argument("--session-id", default=os.environ.get("VIBE_SESSION_ID", "default"))
    parser.add_argument("--include-kdeck", action="store_true")
    args = parser.parse_args()
    serve_stdio(args.domain, args.state_dir, args.session_id, include_kdeck=args.include_kdeck)


if __name__ == "__main__":
    main()
