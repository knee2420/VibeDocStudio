"""Spec-Kit Feature 003 드라이버: mcp-outline (ol_* 6종 + 11종 TreePatchOp + H01~H15 린트 + Staged/Undo)."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Optional

from ..contracts import (
    KernelEffect,
    SessionStateStore,
    StagedProposal,
    ToolDualOutput,
    UndoBatch,
    ValidationIssue,
)
from .vault_ops import resolve_vault_resource

_RESOURCE_TAG_RE = re.compile(r"<<\s*resource\s*:\s*([^>\n]*)\s*>>", re.I)
_CITE_TAG_RE = re.compile(r"<<\s*cite\s*:\s*([^>\n]*)\s*>>", re.I)
_OPEN_TAG_RE = re.compile(r"<<\s*(?:resource|cite)\b", re.I)
_VCLIP_WIKILINK_RE = re.compile(r"\[\[[^\[\]\n]*\.vclip(?:#[^\[\]\n]*)?(?:\|[^\[\]\n]*)?\]\]", re.I)
_WIKILINK_RE = re.compile(r"\[\[([^\[\]\n]+)\]\]")
_BBOX_RE = re.compile(r"[@#]bbox\(\s*\d+(?:\.\d+)?\s*,\s*\d+(?:\.\d+)?\s*,\s*\d+(?:\.\d+)?\s*,\s*\d+(?:\.\d+)?\s*\)", re.I)
_ANCHOR_PATTERNS = (
    _BBOX_RE,
    re.compile(r"#node:[^\s|\]>]+", re.I),
    re.compile(r"#block:[^\s|\]>]+", re.I),
    re.compile(r"#heading:[^\s|\]>]+", re.I),
    re.compile(r"#L\d+(?:-L?\d+)?\b", re.I),
    re.compile(r"#p\d+\b", re.I),
)
_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".avif")
_TEXT_READ_REQUIRED_EXTS = (".md", ".csv", ".txt", ".json", ".vclip")


def _is_image_path(target: str) -> bool:
    clean = (target or "").split("?", 1)[0].split("#", 1)[0].strip().lower()
    return clean.endswith(_IMAGE_EXTS)


def _compute_hash(raw_text: str) -> str:
    return hashlib.sha256(raw_text.encode("utf-8")).hexdigest()[:16]


def _parse_resource_inner(inner: str) -> tuple[str, str, bool]:
    cleaned = (inner or "").strip()
    if not cleaned:
        return "", "", False
    if "|" in cleaned:
        addr, quote = [x.strip() for x in cleaned.split("|", 1)]
    else:
        addr, quote = cleaned, ""
    has_anchor = any(rx.search(addr) for rx in _ANCHOR_PATTERNS)
    wiki = _WIKILINK_RE.search(addr)
    if wiki:
        target = wiki.group(1).split("|", 1)[0].split("#", 1)[0].strip()
        return target, quote, has_anchor
    stripped = addr
    for rx in _ANCHOR_PATTERNS:
        stripped = rx.sub("", stripped)
    stripped = stripped.strip()
    if re.match(r"^https?://", stripped, re.I):
        return stripped.split()[0], quote, has_anchor
    return stripped.split("#", 1)[0].strip(), quote, has_anchor


def _load_outline_doc(p: Path) -> tuple[dict[str, Any], str, str]:
    """정식 gaeddong-outliner({rootNodes:[...]}) · 중첩({nodes:[...]}) · 플랫({rootIds, nodes:{...}}) 모두 지원한다."""
    raw = p.read_text(encoding="utf-8")
    data = json.loads(raw)
    bhash = _compute_hash(raw)
    if isinstance(data.get("rootNodes"), list):
        nested = {
            "_format": "rootNodes",
            "_rawMeta": {k: v for k, v in data.items() if k != "rootNodes"},
            "title": str(data.get("title") or p.stem),
            "nodes": list(data.get("rootNodes") or []),
        }
        return nested, bhash, raw
    if isinstance(data.get("nodes"), dict) and "rootIds" in data:
        # 플랫 맵 → 내부 중첩 트리 변환
        nodes_map = data["nodes"]

        def _build(nid: str) -> dict[str, Any]:
            n = dict(nodes_map.get(nid) or {"id": nid, "text": ""})
            child_ids = n.pop("children", []) or n.pop("childIds", [])
            children = [_build(cid) for cid in child_ids if cid in nodes_map]
            return {
                "id": str(n.get("id") or nid),
                "text": str(n.get("text") or n.get("content") or ""),
                "completed": bool(n.get("completed", False)),
                "collapsed": bool(n.get("collapsed", False)),
                **({"file": n["file"]} if n.get("file") else {}),
                "children": children,
            }

        nested = {
            "_format": "flat",
            "_rawMeta": {k: v for k, v in data.items() if k not in ("nodes", "rootIds")},
            "title": str(data.get("title") or p.stem),
            "nodes": [_build(rid) for rid in data.get("rootIds", []) if rid in nodes_map],
        }
        return nested, bhash, raw

    nested = {
        "_format": "nested",
        "title": str(data.get("title") or p.stem),
        "nodes": list(data.get("nodes") or []),
    }
    return nested, bhash, raw


def _serialize_outline_doc(doc: dict[str, Any]) -> str:
    fmt = doc.get("_format", "rootNodes")
    if fmt == "rootNodes":
        meta = dict(doc.get("_rawMeta") or {})
        meta.setdefault("version", "1.0.0")
        meta.setdefault("id", uuid.uuid4().hex[:12])
        meta["title"] = doc.get("title", meta.get("title", "Untitled"))
        meta.setdefault("defaultView", "bullet")
        meta["rootNodes"] = doc.get("nodes", [])
        return json.dumps(meta, ensure_ascii=False, indent=2) + "\n"
    if fmt == "flat":
        nodes_map: dict[str, Any] = {}
        root_ids: list[str] = []

        def _flatten(node: dict[str, Any]) -> str:
            nid = str(node.get("id") or uuid.uuid4().hex[:12])
            cids = [_flatten(c) for c in node.get("children", [])]
            entry: dict[str, Any] = {
                "id": nid,
                "text": str(node.get("text") or ""),
                "completed": bool(node.get("completed", False)),
                "collapsed": bool(node.get("collapsed", False)),
                "children": cids,
            }
            if node.get("file"):
                entry["file"] = node["file"]
            nodes_map[nid] = entry
            return nid

        for root in doc.get("nodes", []):
            root_ids.append(_flatten(root))
        payload = {
            **dict(doc.get("_rawMeta") or {}),
            "title": doc.get("title", "Untitled"),
            "rootIds": root_ids,
            "nodes": nodes_map,
        }
        return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

    payload = {
        "title": doc.get("title", "Untitled"),
        "nodes": doc.get("nodes", []),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _make_node(item: dict[str, Any] | str) -> dict[str, Any]:
    if isinstance(item, str):
        return {"id": uuid.uuid4().hex[:12], "text": item, "completed": False, "collapsed": False, "children": []}
    node: dict[str, Any] = {
        "id": str(item.get("id") or uuid.uuid4().hex[:12]),
        "text": str(item.get("text") or ""),
        "completed": bool(item.get("completed", False)),
        "collapsed": bool(item.get("collapsed", False)),
        "children": [_make_node(c) for c in (item.get("children") or item.get("items") or [])],
    }
    if item.get("file"):
        node["file"] = item["file"]
    return node


def _find_node_with_parent(
    nodes: list[dict[str, Any]], target_id: str, parent: Optional[dict[str, Any]] = None
) -> Optional[tuple[dict[str, Any], Optional[dict[str, Any]], list[dict[str, Any]], int]]:
    for idx, n in enumerate(nodes):
        if n.get("id") == target_id:
            return n, parent, nodes, idx
        res = _find_node_with_parent(n.get("children", []), target_id, n)
        if res is not None:
            return res
    return None


def _collect_subtree_ids(node: dict[str, Any]) -> set[str]:
    ids = {str(node.get("id"))}
    for c in node.get("children", []):
        ids |= _collect_subtree_ids(c)
    return ids


class OutlineDriver:
    """순수 `.outline` 드라이버 (H01~H15 린트 · 11종 연산 · Staged/Undo)."""

    def __init__(self, store: SessionStateStore, session_id: str, *, enforce_reads: bool = True) -> None:
        self.store = store
        self.session_id = session_id
        self.enforce_reads = enforce_reads

    def _vault_root(self) -> Path:
        st = self.store.load(self.session_id)
        vr = st.get("vaultRoot")
        if not vr or not Path(vr).is_dir():
            raise ValueError(f"MOUNT_DENIED: 유효한 볼트 루트가 설정되지 않았습니다 ({vr})")
        return Path(vr).resolve()

    def _resolve_outline(self, path: str) -> tuple[Path, str]:
        root = self._vault_root()
        resolved = resolve_vault_resource(root, path, self.store.load(self.session_id).get("activePath"))
        if resolved is None or not resolved.is_file():
            raise ValueError(f"아웃라인 파일을 찾을 수 없습니다: {path}")
        return resolved, resolved.relative_to(root).as_posix()

    # --- 읽기 도구 3종 --------------------------------------------------------

    def ol_map(self, path: str, maxDepth: int = 2, maxNodes: int = 120) -> ToolDualOutput:
        p, rel = self._resolve_outline(path)
        doc, bhash, _ = _load_outline_doc(p)
        lines = [f"[.outline 지도] {rel} · 제목={doc['title']} · baseHash={bhash}"]
        count = 0

        def _walk(nodes: list[dict[str, Any]], depth: int) -> None:
            nonlocal count
            for n in nodes:
                if count >= maxNodes:
                    return
                count += 1
                indent = "  " * depth
                extra = f" (+하위 {len(n.get('children', []))})" if depth >= maxDepth and n.get("children") else ""
                file_badge = f" [file:{n['file'].get('target')}]" if n.get("file") else ""
                lines.append(f"{indent}- [{n['id']}] {n.get('text', '')}{file_badge}{extra}")
                if depth < maxDepth:
                    _walk(n.get("children", []), depth + 1)

        _walk(doc["nodes"], 0)
        return ToolDualOutput(for_llm="\n".join(lines), data={"path": rel, "baseHash": bhash, "nodeCount": count})

    def ol_read(self, path: str, nodeId: Optional[str] = None, depth: int = 3, maxNodes: int = 150) -> ToolDualOutput:
        p, rel = self._resolve_outline(path)
        doc, bhash, _ = _load_outline_doc(p)
        if nodeId:
            found = _find_node_with_parent(doc["nodes"], nodeId)
            if not found:
                return ToolDualOutput(for_llm=f"노드를 찾을 수 없습니다: {nodeId}", ok=False, error_code="NODE_NOT_FOUND")
            roots = [found[0]]
        else:
            roots = doc["nodes"]
        lines = [f"[.outline 읽기] {rel} · baseHash={bhash}"]
        count = 0

        def _walk(nodes: list[dict[str, Any]], d: int) -> None:
            nonlocal count
            for n in nodes:
                if count >= maxNodes:
                    return
                count += 1
                indent = "  " * d
                chk = "[x] " if n.get("completed") else ""
                fb = f" [file:{n['file'].get('target')}]" if n.get("file") else ""
                lines.append(f"{indent}- [{n['id']}] {chk}{n.get('text', '')}{fb}")
                if d < depth:
                    _walk(n.get("children", []), d + 1)

        _walk(roots, 0)
        return ToolDualOutput(for_llm="\n".join(lines), data={"path": rel, "baseHash": bhash})

    def ol_find(self, path: str, query: str, limit: int = 30) -> ToolDualOutput:
        p, rel = self._resolve_outline(path)
        doc, bhash, _ = _load_outline_doc(p)
        ql = (query or "").lower()
        hits: list[str] = []

        def _walk(nodes: list[dict[str, Any]]) -> None:
            for n in nodes:
                if len(hits) >= limit:
                    return
                if ql in str(n.get("text", "")).lower() or ql in str(n.get("id", "")).lower():
                    hits.append(f"- [{n['id']}] {n.get('text', '')}")
                _walk(n.get("children", []))

        _walk(doc["nodes"])
        return ToolDualOutput(
            for_llm=f"[.outline 검색 {len(hits)}건] {rel} (baseHash={bhash})\n" + "\n".join(hits)
        )

    # --- 신규 생성 ------------------------------------------------------------

    def ol_create(self, path: str, title: str, items: list[Any]) -> ToolDualOutput:
        st = self.store.load(self.session_id)
        scope = st.get("outlineScope")
        if scope and scope.get("active"):
            return ToolDualOutput(
                for_llm="H04(olCreateBlockedByOutlineScope): 선택 범위(outlineScope) 활성 중에는 별도 .outline 을 생성하지 말고 기존 파일에 ol_propose_patch 를 사용하세요.",
                ok=False,
                error_code="olCreateBlockedByOutlineScope",
            )
        root = self._vault_root()
        clean_rel = path.replace("\\", "/").strip("/")
        if not clean_rel.endswith(".outline"):
            clean_rel += ".outline"
        target = (root / clean_rel).resolve()
        if target != root and root not in target.parents:
            return ToolDualOutput(for_llm=f"MOUNT_DENIED: {path}", ok=False, error_code="MOUNT_DENIED")
        if target.exists():
            return ToolDualOutput(for_llm=f"이미 존재하는 파일입니다: {clean_rel} (ol_propose_patch 를 사용하세요)", ok=False, error_code="ALREADY_EXISTS")

        nodes = [_make_node(it) for it in (items or [])]
        # 텍스트 린트 점검
        lint_err, warnings = self._lint_nodes(clean_rel, nodes)
        if lint_err:
            return lint_err

        doc = {"_format": "rootNodes", "title": title or target.stem, "nodes": nodes}
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_serialize_outline_doc(doc), encoding="utf-8")

        batch = UndoBatch(path=clean_rel, previousContent=None)
        self.store.save_undo_batch(self.session_id, batch)
        eff = KernelEffect(
            type="artifact.mutated",
            payload={"path": clean_rel, "batchId": batch.batchId, "mode": "create", "undoable": True},
        )
        self.store.append_effect(self.session_id, eff)
        return ToolDualOutput(
            for_llm=f"[.outline 생성 · batchId={batch.batchId}] {clean_rel} (제목={doc['title']} · 노드 {len(nodes)}개 · 되돌리기: Undo(batchId=\"{batch.batchId}\"))",
            warnings=warnings,
            effects=[eff],
            data={"path": clean_rel, "batchId": batch.batchId},
        )

    # --- 린트 검증 (H01~H15 + W01~W02) ---------------------------------------

    def _lint_text(self, rel_outline: str, text: str, old_text: Optional[str] = None) -> tuple[Optional[ToolDualOutput], list[ValidationIssue]]:
        warnings: list[ValidationIssue] = []
        # H07: 1불릿 1줄
        if "\n" in text or "\\n" in text:
            return (
                ToolDualOutput(
                    for_llm="H07(LINT_MULTILINE_BULLET): 불릿 텍스트에 줄바꿈(\\n)을 넣을 수 없습니다. 하위 불릿으로 분해하세요.",
                    ok=False,
                    error_code="LINT_MULTILINE_BULLET",
                ),
                warnings,
            )
        # H08: 미닫힘 태그
        opens = len(_OPEN_TAG_RE.findall(text))
        closes = len(_RESOURCE_TAG_RE.findall(text)) + len(_CITE_TAG_RE.findall(text))
        if opens > closes:
            return (
                ToolDualOutput(
                    for_llm="H08(LINT_UNTERMINATED_TAG): <<resource:...>> 태그가 >> 로 닫히지 않았습니다 (발췌 내부에 > 를 넣지 마세요).",
                    ok=False,
                    error_code="LINT_UNTERMINATED_TAG",
                ),
                warnings,
            )
        # H09: 기존 근거 태그 유실
        if old_text and (_RESOURCE_TAG_RE.search(old_text) or _CITE_TAG_RE.search(old_text)):
            if not (_RESOURCE_TAG_RE.search(text) or _CITE_TAG_RE.search(text)):
                return (
                    ToolDualOutput(
                        for_llm="H09(LINT_RESOURCE_TAG_STRIPPED): 기존 <<resource:...>> 근거 태그를 지우거나 일반 위키링크로 덮어쓸 수 없습니다.",
                        ok=False,
                        error_code="LINT_RESOURCE_TAG_STRIPPED",
                    ),
                    warnings,
                )
        # H11: 태그 밖 [[...vclip]] 일반 위키링크
        stripped_tags = _RESOURCE_TAG_RE.sub("", _CITE_TAG_RE.sub("", text))
        if _VCLIP_WIKILINK_RE.search(stripped_tags):
            return (
                ToolDualOutput(
                    for_llm="H11(LINT_VCLIP_PLAIN_WIKILINK): .vclip 근거는 일반 [[...vclip]] 대신 <<resource: 대상.vclip | 발췌>> 형식으로 작성하세요.",
                    ok=False,
                    error_code="LINT_VCLIP_PLAIN_WIKILINK",
                ),
                warnings,
            )

        # 태그별 검증 (H13, H14, H15, W01, W02)
        root = self._vault_root()
        read_paths = set(self.store.get_read_paths(self.session_id))
        for m in _RESOURCE_TAG_RE.finditer(text):
            inner = m.group(1)
            target, quote, has_anchor = _parse_resource_inner(inner)
            if not target:
                return (
                    ToolDualOutput(
                        for_llm="H13(LINT_MALFORMED_RESOURCE_TAG): <<resource:...>> 대상 경로가 비어 있습니다.",
                        ok=False,
                        error_code="LINT_MALFORMED_RESOURCE_TAG",
                    ),
                    warnings,
                )
            is_url = bool(re.match(r"^https?://", target, re.I))
            # H14: 로컬 이미지에 #bbox 없이 <<resource:...>> 사용 금지
            if not is_url and _is_image_path(target) and not _BBOX_RE.search(inner):
                return (
                    ToolDualOutput(
                        for_llm=f"H14(LINT_IMAGE_USE_OUTLINE_FILE): 일반 이미지({target})는 <<resource:...>> 대신 set_file / ol_attach_resource(mode='file') 네이티브 첨부를 사용하세요.",
                        ok=False,
                        error_code="LINT_IMAGE_USE_OUTLINE_FILE",
                    ),
                    warnings,
                )
            if not is_url:
                resolved = resolve_vault_resource(root, target, rel_outline)
                if resolved is None:
                    return (
                        ToolDualOutput(
                            for_llm=f"H13(LINT_MISSING_RESOURCE_TARGET): 볼트에서 원천 파일을 찾을 수 없습니다 ({target}).",
                            ok=False,
                            error_code="LINT_MISSING_RESOURCE_TARGET",
                        ),
                        warnings,
                    )
                rel_res = resolved.relative_to(root).as_posix()
                # H15 / W02: 텍스트 원천 열람 여부 검증
                if rel_res.lower().endswith(_TEXT_READ_REQUIRED_EXTS) and rel_res not in read_paths:
                    if self.enforce_reads:
                        return (
                            ToolDualOutput(
                                for_llm=f"H15(LINT_UNREAD_RESOURCE_SOURCE): 원천 '{rel_res}' 을(를) 이 세션에서 열람한 기록이 없습니다. read_file 로 원문을 확인한 뒤 인용하세요.",
                                ok=False,
                                error_code="LINT_UNREAD_RESOURCE_SOURCE",
                            ),
                            warnings,
                        )
                    warnings.append(
                        ValidationIssue(
                            level="warning",
                            code="LINT_UNREAD_RESOURCE_SOURCE",
                            message=f"원천 '{rel_res}' 열람 기록 부재 (비강제 모드)",
                        )
                    )
            if not quote and not has_anchor:
                warnings.append(
                    ValidationIssue(
                        level="warning",
                        code="LINT_RESOURCE_WITHOUT_QUOTE",
                        message=f"'{target}' 인용에 발췌문(| ...)과 위치 앵커가 모두 없어 페어 탭 자동 하이라이트가 제한됩니다.",
                    )
                )
        return None, warnings

    def _lint_nodes(self, rel_outline: str, nodes: list[dict[str, Any]]) -> tuple[Optional[ToolDualOutput], list[ValidationIssue]]:
        warnings: list[ValidationIssue] = []
        for n in nodes:
            err, w = self._lint_text(rel_outline, str(n.get("text") or ""))
            warnings.extend(w)
            if err:
                return err, warnings
            if n.get("file"):
                ft = str((n["file"] or {}).get("target") or "")
                if ft.lower().endswith(".vclip"):
                    return (
                        ToolDualOutput(
                            for_llm="H10(LINT_VCLIP_SET_FILE_ABUSE): .vclip 은 set_file 로 붙이지 말고 <<resource: 대상.vclip | 발췌>> 로 기입하세요.",
                            ok=False,
                            error_code="LINT_VCLIP_SET_FILE_ABUSE",
                        ),
                        warnings,
                    )
            err2, w2 = self._lint_nodes(rel_outline, n.get("children", []))
            warnings.extend(w2)
            if err2:
                return err2, warnings
        return None, warnings

    # --- 11종 TreePatchRequest 적용 엔진 --------------------------------------

    def _apply_ops_to_doc(
        self,
        rel_outline: str,
        doc: dict[str, Any],
        ops: list[dict[str, Any]],
        allowed_ids: Optional[set[str]] = None,
    ) -> tuple[Optional[ToolDualOutput], list[ValidationIssue]]:
        warnings: list[ValidationIssue] = []
        for op_obj in ops:
            op = str(op_obj.get("op") or "").strip()
            # H12: 숨겨진 nodeEvidence 사이드카 금지
            if "nodeEvidence" in op_obj:
                return (
                    ToolDualOutput(
                        for_llm="H12(LINT_SIDECAR_ONLY_EVIDENCE): 숨겨진 nodeEvidence 사이드카 대신 편집 가능한 <<resource:...>> 하위 불릿을 사용하세요.",
                        ok=False,
                        error_code="LINT_SIDECAR_ONLY_EVIDENCE",
                    ),
                    warnings,
                )

            target_id = op_obj.get("targetId") or op_obj.get("nodeId")
            if allowed_ids is not None and target_id and str(target_id) not in allowed_ids:
                return (
                    ToolDualOutput(
                        for_llm=f"H02(outOfScope): 선택 범위 밖의 노드({target_id})는 수정할 수 없습니다.",
                        ok=False,
                        error_code="outOfScope",
                    ),
                    warnings,
                )

            if op == "replace":
                if op_obj.get("items") or op_obj.get("children"):
                    return (
                        ToolDualOutput(
                            for_llm="H05(replaceNestedNotAllowed): replace 는 단일 노드 text 만 변경합니다. 하위 추가는 insert_after(inside=true, items=[...]) 를 사용하세요.",
                            ok=False,
                            error_code="replaceNestedNotAllowed",
                        ),
                        warnings,
                    )
                found = _find_node_with_parent(doc["nodes"], str(target_id))
                if not found:
                    return ToolDualOutput(for_llm=f"대상 노드 미발견: {target_id}", ok=False, error_code="NODE_NOT_FOUND"), warnings
                node = found[0]
                new_text = str(op_obj.get("text") or "")
                err, w = self._lint_text(rel_outline, new_text, old_text=str(node.get("text") or ""))
                warnings.extend(w)
                if err:
                    return err, warnings
                node["text"] = new_text

            elif op in ("insert_before", "insert_after"):
                found = _find_node_with_parent(doc["nodes"], str(target_id))
                if not found:
                    return ToolDualOutput(for_llm=f"대상 노드 미발견: {target_id}", ok=False, error_code="NODE_NOT_FOUND"), warnings
                node, _, siblings, idx = found
                new_nodes = [_make_node(it) for it in (op_obj.get("items") or [])]
                err, w = self._lint_nodes(rel_outline, new_nodes)
                warnings.extend(w)
                if err:
                    return err, warnings
                if op == "insert_after" and op_obj.get("inside"):
                    node.setdefault("children", [])
                    node["children"] = new_nodes + node["children"]
                elif op == "insert_before":
                    siblings[idx:idx] = new_nodes
                else:
                    siblings[idx + 1 : idx + 1] = new_nodes
                if allowed_ids is not None:
                    for nn in new_nodes:
                        allowed_ids |= _collect_subtree_ids(nn)

            elif op == "append_root":
                if allowed_ids is not None:
                    return ToolDualOutput(for_llm="H02(outOfScope): outlineScope 활성 중 append_root 는 허용되지 않습니다.", ok=False, error_code="outOfScope"), warnings
                new_nodes = [_make_node(it) for it in (op_obj.get("items") or [])]
                err, w = self._lint_nodes(rel_outline, new_nodes)
                warnings.extend(w)
                if err:
                    return err, warnings
                doc["nodes"].extend(new_nodes)

            elif op == "delete":
                found = _find_node_with_parent(doc["nodes"], str(target_id))
                if not found:
                    return ToolDualOutput(for_llm=f"대상 노드 미발견: {target_id}", ok=False, error_code="NODE_NOT_FOUND"), warnings
                node, _, siblings, idx = found
                if node.get("children") and not op_obj.get("recursively"):
                    return (
                        ToolDualOutput(
                            for_llm=f"H06(deleteChildrenNeedsRecursive): 자식 {len(node['children'])}개가 있는 노드({target_id})를 지우려면 recursively=true 를 명시하세요.",
                            ok=False,
                            error_code="deleteChildrenNeedsRecursive",
                        ),
                        warnings,
                    )
                siblings.pop(idx)

            elif op == "move":
                nid = str(op_obj.get("nodeId") or "")
                dst_id = str(op_obj.get("targetId") or "")
                pos = str(op_obj.get("position") or "after")
                src = _find_node_with_parent(doc["nodes"], nid)
                if not src:
                    return ToolDualOutput(for_llm=f"이동 원본 미발견: {nid}", ok=False, error_code="NODE_NOT_FOUND"), warnings
                moved_node = src[2].pop(src[3])
                dst = _find_node_with_parent(doc["nodes"], dst_id)
                if not dst:
                    src[2].insert(src[3], moved_node)
                    return ToolDualOutput(for_llm=f"이동 대상 미발견: {dst_id}", ok=False, error_code="NODE_NOT_FOUND"), warnings
                dnode, _, dsib, didx = dst
                if pos == "inside":
                    dnode.setdefault("children", []).append(moved_node)
                elif pos == "before":
                    dsib.insert(didx, moved_node)
                else:
                    dsib.insert(didx + 1, moved_node)

            elif op == "indent":
                found = _find_node_with_parent(doc["nodes"], str(target_id))
                if found and found[3] > 0:
                    prev_sib = found[2][found[3] - 1]
                    node = found[2].pop(found[3])
                    prev_sib.setdefault("children", []).append(node)

            elif op == "outdent":
                found = _find_node_with_parent(doc["nodes"], str(target_id))
                if found and found[1] is not None:
                    parent_info = _find_node_with_parent(doc["nodes"], str(found[1]["id"]))
                    if parent_info:
                        node = found[2].pop(found[3])
                        parent_info[2].insert(parent_info[3] + 1, node)

            elif op in ("toggle_complete", "complete", "uncomplete"):
                found = _find_node_with_parent(doc["nodes"], str(target_id))
                if found:
                    if op == "complete":
                        found[0]["completed"] = True
                    elif op == "uncomplete":
                        found[0]["completed"] = False
                    else:
                        found[0]["completed"] = bool(op_obj["completed"]) if "completed" in op_obj else not bool(found[0].get("completed"))

            elif op == "set_collapsed":
                found = _find_node_with_parent(doc["nodes"], str(target_id))
                if found:
                    found[0]["collapsed"] = bool(op_obj.get("collapsed", True))

            elif op == "set_file":
                found = _find_node_with_parent(doc["nodes"], str(target_id))
                if not found:
                    return ToolDualOutput(for_llm=f"대상 노드 미발견: {target_id}", ok=False, error_code="NODE_NOT_FOUND"), warnings
                file_obj = op_obj.get("file") or {"target": op_obj.get("target", "")}
                ftarget = str(file_obj.get("target") or "")
                if ftarget.lower().endswith(".vclip"):
                    return (
                        ToolDualOutput(
                            for_llm="H10(LINT_VCLIP_SET_FILE_ABUSE): .vclip 은 set_file 로 붙이지 말고 <<resource: 대상.vclip | 발췌>> 로 기입하세요.",
                            ok=False,
                            error_code="LINT_VCLIP_SET_FILE_ABUSE",
                        ),
                        warnings,
                    )
                found[0]["file"] = {"target": ftarget}

            elif op == "clear_file":
                found = _find_node_with_parent(doc["nodes"], str(target_id))
                if found:
                    found[0].pop("file", None)
            else:
                return ToolDualOutput(for_llm=f"지원하지 않는 연산입니다: {op}", ok=False, error_code="UNSUPPORTED_OP"), warnings

        return None, warnings

    # --- Staged 제안 제출 & 첨부 ---------------------------------------------

    def ol_propose_patch(
        self,
        path: str,
        baseHash: str,
        ops: list[dict[str, Any]],
        summary: str = "",
    ) -> ToolDualOutput:
        p, rel = self._resolve_outline(path)
        st = self.store.load(self.session_id)
        scope = st.get("outlineScope")
        allowed_ids: Optional[set[str]] = None
        if scope and scope.get("active"):
            scope_path = str(scope.get("path") or "").replace("\\", "/").strip("/")
            if scope_path and scope_path != rel:
                return ToolDualOutput(
                    for_llm=f"H03(outOfScopeFile): 활성 outlineScope 파일({scope_path}) 외 다른 파일({rel})은 수정할 수 없습니다.",
                    ok=False,
                    error_code="outOfScopeFile",
                )
            doc_cur, _, _ = _load_outline_doc(p)
            allowed_ids = set()
            for root_id in scope.get("allowedNodeIds") or []:
                found = _find_node_with_parent(doc_cur["nodes"], str(root_id))
                if found:
                    allowed_ids |= _collect_subtree_ids(found[0])

        doc, current_hash, _ = _load_outline_doc(p)
        if baseHash and baseHash != current_hash:
            return ToolDualOutput(
                for_llm=f"CONFLICT_BASE_HASH: 파일이 변경되었습니다 (제출={baseHash} != 현재={current_hash}). ol_read 로 최신 baseHash 를 다시 확인하세요.",
                ok=False,
                error_code="CONFLICT_BASE_HASH",
            )

        dry_doc = copy.deepcopy(doc)
        err, warnings = self._apply_ops_to_doc(rel, dry_doc, ops, allowed_ids=allowed_ids)
        if err:
            return err

        prop = StagedProposal(
            sessionId=self.session_id,
            path=rel,
            baseHash=current_hash,
            summary=summary or f"{rel} 패치 {len(ops)}건",
            ops=ops,
            previewText=_serialize_outline_doc(dry_doc)[:2000],
            warnings=warnings,
        )
        self.store.save_proposal(self.session_id, prop)

        effects = [
            KernelEffect(
                type="proposal.staged",
                payload={
                    "proposalId": prop.proposalId,
                    "target": rel,
                    "summary": prop.summary,
                    "opCount": len(ops),
                    "baseHash": current_hash,
                    "ops": ops,
                },
            )
        ]
        if warnings:
            effects.append(
                KernelEffect(
                    type="validation.report",
                    payload={"warnings": [w.model_dump() for w in warnings]},
                )
            )
        for eff in effects:
            self.store.append_effect(self.session_id, eff)

        targets = ", ".join(str(o.get("targetId") or o.get("nodeId") or "root") for o in ops[:5])
        return ToolDualOutput(
            for_llm=f"[Staged 제출 · proposalId={prop.proposalId}] {prop.summary} (요청 {len(ops)}건 · 대상 {targets} · 사용자 승인 전까지 원본 파일은 변경되지 않음)",
            warnings=warnings,
            effects=effects,
            data={"proposalId": prop.proposalId, "path": rel, "opCount": len(ops)},
        )

    def ol_attach_resource(
        self,
        path: str,
        baseHash: str,
        targetId: str,
        resourceTarget: str,
        mode: str = "resource",
        anchor: str = "",
        quote: str = "",
    ) -> ToolDualOutput:
        if resourceTarget.lower().endswith(".vclip") and mode != "resource":
            return ToolDualOutput(
                for_llm="H10(LINT_VCLIP_SET_FILE_ABUSE): .vclip 은 mode='resource' 로만 첨부할 수 있습니다.",
                ok=False,
                error_code="LINT_VCLIP_SET_FILE_ABUSE",
            )
        if mode == "file":
            ops = [{"op": "set_file", "targetId": targetId, "file": {"target": resourceTarget}}]
            return self.ol_propose_patch(path, baseHash, ops, summary=f"이미지 네이티브 첨부: {resourceTarget}")
        addr = f"{resourceTarget} {anchor}".strip() if anchor else resourceTarget
        tag = f"<<resource: {addr} | {quote.strip()}>>" if quote.strip() else f"<<resource: {addr}>>"
        ops = [{"op": "insert_after", "targetId": targetId, "inside": True, "items": [{"text": tag}]}]
        return self.ol_propose_patch(path, baseHash, ops, summary=f"근거 인용 추가: {resourceTarget}")

    # --- 승인 반영 및 Undo ----------------------------------------------------

    def apply_proposal(self, proposal_id: str) -> ToolDualOutput:
        prop = self.store.get_proposal(self.session_id, proposal_id)
        if not prop:
            return ToolDualOutput(for_llm=f"제안서를 찾을 수 없습니다: {proposal_id}", ok=False, error_code="PROPOSAL_NOT_FOUND")
        p, rel = self._resolve_outline(prop.path)
        doc, current_hash, raw_before = _load_outline_doc(p)
        if prop.baseHash != current_hash:
            prop.status = "conflict"
            self.store.save_proposal(self.session_id, prop)
            return ToolDualOutput(
                for_llm=f"CONFLICT_BASE_HASH: 승인 대기 중 원본이 변경되었습니다 ({prop.baseHash} != {current_hash}).",
                ok=False,
                error_code="CONFLICT_BASE_HASH",
            )
        err, _ = self._apply_ops_to_doc(rel, doc, prop.ops)
        if err:
            return err
        batch = UndoBatch(path=rel, previousContent=raw_before)
        self.store.save_undo_batch(self.session_id, batch)
        tmp = p.with_suffix(".outline.tmp")
        tmp.write_text(_serialize_outline_doc(doc), encoding="utf-8")
        os.replace(tmp, p)
        prop.status = "applied"
        self.store.save_proposal(self.session_id, prop)
        eff = KernelEffect(
            type="artifact.mutated",
            payload={"path": rel, "batchId": batch.batchId, "proposalId": proposal_id, "mode": "apply", "undoable": True},
        )
        self.store.append_effect(self.session_id, eff)
        return ToolDualOutput(
            for_llm=f"[승인 반영 완료 · batchId={batch.batchId}] {rel} ({prop.summary})",
            effects=[eff],
            data={"batchId": batch.batchId, "path": rel},
        )

    def reject_proposal(self, proposal_id: str) -> ToolDualOutput:
        prop = self.store.get_proposal(self.session_id, proposal_id)
        if not prop:
            return ToolDualOutput(for_llm=f"제안서를 찾을 수 없습니다: {proposal_id}", ok=False, error_code="PROPOSAL_NOT_FOUND")
        prop.status = "rejected"
        self.store.save_proposal(self.session_id, prop)
        return ToolDualOutput(for_llm=f"[제안 거부] {proposal_id} (원본 파일 무변경)", data={"proposalId": proposal_id})

    def undo_batch(self, batch_id: str) -> ToolDualOutput:
        batch = self.store.get_undo_batch(self.session_id, batch_id)
        if not batch:
            return ToolDualOutput(for_llm=f"Undo 배치를 찾을 수 없습니다: {batch_id}", ok=False, error_code="BATCH_NOT_FOUND")
        root = self._vault_root()
        target = (root / batch.path).resolve()
        if target != root and root not in target.parents:
            return ToolDualOutput(for_llm="MOUNT_DENIED", ok=False, error_code="MOUNT_DENIED")
        if batch.previousContent is None:
            if target.exists():
                target.unlink()
        else:
            target.write_text(batch.previousContent, encoding="utf-8")
        eff = KernelEffect(
            type="artifact.mutated",
            payload={"path": batch.path, "batchId": batch_id, "mode": "undo", "undoable": False},
        )
        self.store.append_effect(self.session_id, eff)
        return ToolDualOutput(for_llm=f"[Undo 완료] {batch.path} 원상 복구", effects=[eff], data={"path": batch.path})
