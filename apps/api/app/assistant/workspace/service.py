"""리소스 작업 공간 — Composer 세션에 RM 자료를 "마운트" 하고, agy 가 직접 돌아다니게 한다.

흐름:
1. 프론트가 체크된 자료 목록을 `resource-mount` 첨부 하나로 보낸다 (본문 · 스니펫 없이 경로만).
2. 서버가 세션 마운트를 `mounts.json` 에 쓰고, 첨부 본문을 지도(폴더 · 파일 수 · 동일본 · 허브 파일)로 바꾼다.
3. agy 가 vibefs MCP 도구로 위치를 찾고 내장 `read_file` 로 줄 범위를 읽는다. 훅이 쓰기 · 터미널을 막고
   마운트 밖 읽기를 막으며, 읽은 범위를 `reads.jsonl` 에 남긴다.
4. 턴이 끝나면 서버가 읽은 범위(커버리지)를 계산해 보여 주고, "전체" 를 요구한 작업이면 남은 파일을 이어 읽게 한다.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from harness_kit import packs

from app.core.process_tree import CREATE_NO_WINDOW
from vibefs.index import MountItem, WorkspaceIndex
from vibefs.mapper import build_map
from vibefs.proposals import ProposalStore
from vibefs.sandbox import ENTRY, prepare_sandbox
from vibefs.store import Coverage, WorkspaceStore, coverage
from vibefs.workbench import Workbench

logger = logging.getLogger(__name__)

MOUNT_KIND = "resource-mount"
#: 프론트가 매 메시지 보내는 작업대 상태 (열린 문서 · 범위 · 활성 레퍼런스와 핀 · 선택 칸)
WORKBENCH_KIND = "workbench"
#: 이 버전보다 낮은 agy 는 작업 폴더 훅 · 플러그인 MCP 동작을 확인하지 않았다
MIN_AGY_VERSION = (1, 5, 0)
_INTENTS = "resource:intents.ko.json"
_compiled_intents: dict[int, dict[str, Any]] = {}


def _intents() -> dict[str, Any]:
    """'전체 읽기' 요청 감지 어휘 — 하네스 resource 팩."""
    raw = packs.data(_INTENTS)
    hit = _compiled_intents.get(id(raw))
    if hit is None:
        hit = {k: (packs.compile_rx(v) if isinstance(v, dict) else set(v) if isinstance(v, list) else v)
               for k, v in raw.items() if not k.startswith("_")}
        _compiled_intents.clear()
        _compiled_intents[id(raw)] = hit
    return hit

def strip_recap(text: str) -> str:
    """[이전 대화 요약 …] … [/이전 대화 요약] 블록을 제거한다."""
    if not text:
        return ""
    return re.sub(
        r"\[(?:이전|지난)\s*대화\s*요약[^\]]*\].*?\[/(?:이전|지난)\s*대화\s*요약\]",
        "",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    ).strip()


def detect_full_read_intent(text: str) -> tuple[bool, Optional[str]]:
    """전체 읽기 의도 및 대상 카테고리/범위 추출."""
    if not text:
        return False, None
    clean = strip_recap(text)
    clean = re.sub(r"\[.*?\]", "", clean)
    lex = _intents()
    if lex["casualExclusions"].search(clean) and not lex["fullReadExplicit"].search(clean):
        return False, None
    for pattern in (lex["categoryPluralRead"], lex["allOfTarget"]):
        for m in pattern.finditer(clean):
            target = m.group("target")
            if len(target) > 2:
                target = re.sub(r"(에서|으로|에게|로|을|를|은|는|이|가|의|과|와)$", "", target)
            if target not in lex["notTargets"]:
                return True, target
    if lex["fullReadExplicit"].search(clean):
        return True, None
    return False, None


def wants_full_read(text: str) -> bool:
    return detect_full_read_intent(text)[0]


@dataclass
class MountState:
    signature: str
    index: WorkspaceIndex


class ResourceWorkspace:
    def __init__(self, *, state_dir: Path, sandbox_dir: Path, python_exe: str = sys.executable,
                 agy_executable: Optional[str] = None, transport: str = "acp",
                 documents_root: Optional[Path] = None, references_root: Optional[Path] = None,
                 vault_roots: Optional[Callable[[str], Optional[str]]] = None) -> None:
        self.state_dir = Path(state_dir)
        #: 볼트 id → 볼트 루트 절대 경로 (playground v2: 문서가 볼트 파일이다). 없으면 볼트 모드를 받지 않는다.
        self.vault_roots = vault_roots
        #: 작업 문서 저장소 (`data/knowledge/documents/<docId>/document.vdoc.json`)
        self.documents_root = Path(documents_root) if documents_root else None
        #: 레퍼런스 라이브러리 항목 폴더 (`data/knowledge/references/items/<refId>/`)
        self.references_root = Path(references_root) if references_root else None
        self.sandbox_dir = Path(sandbox_dir)
        self.python_exe = python_exe
        self.agy_executable = agy_executable
        self.transport = (transport or "acp").lower()
        self.store = WorkspaceStore(str(self.state_dir))
        self.proposals = ProposalStore(str(self.state_dir))
        self._indexes: dict[str, tuple[float, WorkspaceIndex]] = {}
        self._lock = threading.Lock()
        self.agy_version: Optional[str] = None
        self.version_ok: Optional[bool] = None

    # --- 기동 --------------------------------------------------------------------

    def prepare(self, include_plugin: Optional[bool] = None) -> None:
        """예열 풀보다 먼저: 샌드박스 `.agents/` 설정 · 오래된 원장 정리 · agy 버전 확인(뒤에서)."""
        if include_plugin is None:
            include_plugin = (self.transport == "stream")
        changed = prepare_sandbox(self.sandbox_dir, self.state_dir, self.python_exe, include_plugin=include_plugin)
        if changed:
            logger.info("[workspace] agy 작업 폴더 설정을 썼습니다: %s", ", ".join(changed))
        try:
            self.store.prune()
        except OSError:
            pass
        if self.agy_executable:
            threading.Thread(target=self._check_version, name="agy-version", daemon=True).start()

    def _check_version(self) -> None:
        try:
            out = subprocess.run([self.agy_executable or "agy", "--version"], capture_output=True, text=True,
                                 timeout=30, creationflags=CREATE_NO_WINDOW).stdout.strip()
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("[workspace] agy 버전 확인 실패: %s", exc)
            return
        self.agy_version = out
        nums = tuple(int(x) for x in re.findall(r"\d+", out)[:3])
        self.version_ok = bool(nums) and nums >= MIN_AGY_VERSION
        if not self.version_ok:
            logger.warning("[workspace] agy %s — 작업 폴더 훅 · MCP 는 1.5 이상에서 확인했습니다. 쓰기 차단이 안 될 수 있습니다.", out)
        else:
            logger.info("[workspace] agy %s", out)

    def status(self) -> dict[str, Any]:
        return {"agyVersion": self.agy_version, "versionOk": self.version_ok,
                "mounts": [{"session": m.session_id, "items": len(m.items), "conversations": m.conversation_ids}
                           for m in self.store.mounts()]}

    def mcp_server_spec(self, session_id: str = "") -> list[dict[str, Any]]:
        """ACP session/new 시 전달할 단일 공유 vibefs MCP 서버 사양.

        agy 는 command/args/env 가 다르면 매 세션마다 별도 vibefs_<hash> 프로세스를 비동기로 띄워
        도구 수를 N배로 늘리고 새 세션 첫 턴에 도구가 누락된다.
        따라서 --session 없이 단일 서버를 공유하고, 호출마다 _meta 의 agy conversation_id 로
        세션(mounts.json · workbench.json)을 격리 라우팅한다(engine_session 시점에 prompt 전 선바인딩).
        """
        _ = session_id
        return [
            {
                "name": "vibefs",
                "command": self.python_exe.replace("\\", "/"),
                "args": [
                    "-I",
                    str(ENTRY.resolve()).replace("\\", "/"),
                    "mcp",
                    "--state",
                    str(self.state_dir.resolve()).replace("\\", "/"),
                ],
                "env": [
                    # 문서 짓기 도구(dc_*)가 문서 API 로 읽고 쓴다 (저장 버전 · 이력 · 프로젝트 연결이 사람 편집과 같은 길)
                    {"name": "VIBE_API_BASE", "value": os.environ.get("VIBE_API_BASE", "http://127.0.0.1:8090")},
                ],
            }
        ]

    # --- 마운트 --------------------------------------------------------------------

    @staticmethod
    def parse_payload(content: str) -> tuple[list[MountItem], list[str], dict[str, str]]:
        try:
            raw = json.loads(content or "[]")
        except ValueError:
            return [], [], {}
        if isinstance(raw, list):
            items = [MountItem.from_dict(r) for r in raw if isinstance(r, dict)]
            return [i for i in items if i], [], {}
        if not isinstance(raw, dict):
            return [], [], {}
        id_map = {str(k): str(v) for k, v in (raw.get("idMap") or {}).items()}
        roots_raw = raw.get("roots") or []
        files_raw = raw.get("files") or []
        items_raw = raw.get("items") or []
        roots: list[str] = []
        parsed_items: list[MountItem] = []
        if roots_raw or files_raw:
            for r in roots_raw:
                if isinstance(r, dict):
                    m = MountItem.from_dict(r)
                    if m:
                        m.kind = "dir"
                        parsed_items.append(m)
                        roots.append(m.path)
            for f in files_raw:
                if isinstance(f, dict):
                    m = MountItem.from_dict(f)
                    if m:
                        m.kind = "file"
                        parsed_items.append(m)
        else:
            for r in items_raw:
                if isinstance(r, dict):
                    m = MountItem.from_dict(r)
                    if m:
                        parsed_items.append(m)
        return parsed_items, roots, id_map

    @staticmethod
    def parse_items(content: str) -> list[MountItem]:
        return ResourceWorkspace.parse_payload(content)[0]

    def mount(
        self,
        session_id: str,
        items: list[MountItem],
        conversation_id: Optional[str] = None,
        roots: Optional[list[str]] = None,
        id_map: Optional[dict[str, str]] = None,
    ) -> MountState:
        mount = self.store.set_mount(session_id, items, conversation_id, roots=roots, id_map=id_map)
        return MountState(mount.signature, self.index(mount.signature, items, id_map=id_map))

    def unmount(self, session_id: str) -> None:
        self.store.drop(session_id)

    def bind(self, session_id: str, conversation_id: Optional[str]) -> None:
        self.store.bind_conversation(session_id, conversation_id)
        self.store.bind_workbench_conversation(session_id, conversation_id)

    def proposals_since(self, session_id: str, since: float = 0.0) -> list[dict[str, Any]]:
        """이번 턴(since) 이후 wb_propose 로 기록된 작업대 개편 제안을 반환한다."""
        return self.proposals.list(session_id, since=since)

    def index(self, signature: str, items: list[MountItem], id_map: Optional[dict[str, str]] = None) -> WorkspaceIndex:
        with self._lock:
            cached = self._indexes.get(signature)
            if cached and time.time() - cached[0] < 30:
                return cached[1]
        started = time.monotonic()
        built = WorkspaceIndex.build(items, id_map=id_map)
        logger.info("[workspace] 색인: 파일 %d개 · %.2fs", len(built.files), time.monotonic() - started)
        with self._lock:
            self._indexes = {signature: (time.time(), built)}
        return built

    def roots_for(self, session_id: str) -> list[str]:
        roots: list[str] = []
        mount = self.store.mount_for(session_id)
        if mount:
            if mount.roots:
                roots.extend(mount.roots)
            else:
                ix = self.index(mount.signature, mount.items, id_map=mount.id_map)
                roots.extend(ix.roots)
        wb = self.store.workbench_for(session_id)
        for ref in (wb or {}).get("references") or []:
            if isinstance(ref, dict) and ref.get("dir"):
                shots_dir = os.path.join(str(ref["dir"]), "shots")
                if os.path.isdir(shots_dir) and shots_dir not in roots:
                    roots.append(shots_dir)
        return roots

    # --- 작업대 (에디터 · 레퍼런스 · 이력) ----------------------------------------------------

    def _doc_path(self, doc_id: str, root: Optional[Path]) -> Optional[str]:
        if not doc_id or root is None:
            return None
        safe = re.sub(r"[^\w.-]", "_", doc_id)
        path = root / safe / "document.vdoc.json"
        return str(path) if path.is_file() else None

    def _vault_root(self, vault_id: str) -> Optional[Path]:
        if not vault_id or self.vault_roots is None:
            return None
        try:
            root = self.vault_roots(vault_id)
        except Exception as exc:  # 없는 볼트 · 레지스트리 오류 — 볼트 모드 없이 이어간다
            logger.warning("[workspace] 볼트 루트를 찾지 못했다 %s: %s", vault_id, exc)
            return None
        if not root or not os.path.isdir(root):
            return None
        return Path(root).resolve()

    @staticmethod
    def vault_rel_path(raw: Any) -> Optional[str]:
        """볼트 상대 경로 정규화 — 절대 경로 · 상위 폴더(`..`) · 드라이브 문자는 거부한다."""
        rel = str(raw or "").replace("\\", "/").strip().strip("/")
        if not rel or ":" in rel or any(part in ("", ".", "..") for part in rel.split("/")):
            return None
        return rel

    def _vault_doc_path(self, root: Optional[Path], raw: Any) -> Optional[str]:
        rel = self.vault_rel_path(raw)
        if root is None or rel is None:
            return None
        path = (root / rel).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            logger.warning("[workspace] 볼트 밖 문서 경로 거부: %s", raw)
            return None
        return str(path) if path.is_file() else None

    def _ref_dir(self, ref_id: str, root: Optional[Path]) -> Optional[str]:
        if not ref_id or root is None:
            return None
        safe = re.sub(r"[^\w.-]", "_", ref_id)
        path = root / safe
        return str(path) if (path / "ref.json").is_file() else None

    def _fixture_root(self, value: Any, label: str) -> Optional[Path]:
        if not value:
            return None
        try:
            path = Path(str(value)).resolve()
            path.relative_to(self.state_dir.resolve().parent.parent)
            return path
        except (OSError, ValueError):
            logger.warning("[workspace] 작업대 %s 거부: %s", label, value)
            return None

    @staticmethod
    def _consensus(project_id: str, ref_root: Optional[Path]) -> dict[str, list[dict[str, Any]]]:
        """프로젝트 바인딩(`<references>/bindings/<projectId>.json`)의 확정 해석 카드 — refId → 카드 목록. 읽기만 한다."""
        if not project_id or ref_root is None or not re.fullmatch(r"[\w.-]+", project_id):
            return {}
        path = ref_root.parent / "bindings" / f"{project_id}.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {str(e.get("refId")): [c for c in e.get("consensus") or [] if isinstance(c, dict) and c.get("cardId")]
                for e in raw.get("entries") or [] if isinstance(e, dict) and e.get("refId")}

    def set_workbench(self, session_id: str, content: str) -> Optional[Workbench]:
        """프론트의 작업대 첨부 → 문서 · 레퍼런스 경로를 풀어 세션 작업대로 저장한다 (vibefs 가 읽는다)."""
        try:
            raw = json.loads(content or "{}")
        except ValueError:
            return None
        if not isinstance(raw, dict):
            return None
        # 평가 픽스처는 state 아래 자기 폴더를 쓴다 (그 밖의 경로는 받지 않는다)
        root = self._fixture_root(raw.get("documentsRoot"), "documentsRoot") or self.documents_root
        ref_root = self._fixture_root(raw.get("referencesRoot"), "referencesRoot") or self.references_root
        scope = raw.get("scope") or {}
        project_id = str(raw.get("projectId") or "")
        prev = self.store.workbench_for(session_id) or {}
        same_proj = str(prev.get("projectId") or "") == project_id
        adopted = list(prev.get("adoptedDocs") or []) if same_proj else []
        designated = str(raw.get("designatedDocId") or "").strip() or None
        if designated and designated not in adopted:
            adopted.append(designated)
        consensus = self._consensus(project_id, ref_root)
        # 볼트 모드 (playground v2): 문서는 볼트 파일이다 — docId 대신 볼트 상대 경로로 찾는다
        vault_id = str(raw.get("vaultId") or "").strip()
        vault_root = self._vault_root(vault_id)
        if vault_root is not None:
            doc_rel = self.vault_rel_path(raw.get("docVaultPath"))
            doc_path = None if scope.get("mode") == "off" else self._vault_doc_path(vault_root, doc_rel)
            project_docs = []
            for d in raw.get("projectDocs") or []:
                if not isinstance(d, dict) or not d.get("docId"):
                    continue
                rel = self.vault_rel_path(d.get("vaultPath"))
                if rel is None:
                    continue
                project_docs.append({**d, "vaultPath": rel})
        else:
            doc_rel = None
            doc_path = None if scope.get("mode") == "off" else self._doc_path(str(raw.get("docId") or ""), root)
            project_docs = [dict(d) for d in (raw.get("projectDocs") or []) if isinstance(d, dict) and d.get("docId")]
        state = {
            "projectId": project_id,
            "documentsRoot": None if vault_root is not None else (str(root) if root else None),
            "docId": raw.get("docId"),
            "docPath": doc_path,
            **({"vaultId": vault_id, "vaultRoot": str(vault_root), "docVaultPath": doc_rel,
                "draftFolder": self.vault_rel_path(raw.get("draftFolder")) or "",
                # 화면의 RW/RO — 에이전트 쓰기(dc_* · rs_* · vf_*)도 이것을 따른다
                "readOnly": bool(raw.get("readOnly")),
                # 사용자가 @폴더(대상) 으로 지정한 허용 쓰기 범위 (비면 볼트 전체)
                "targetFolders": [
                    rel for rel in (self.vault_rel_path(f) if f else "" for f in (raw.get("targetFolders") or []))
                    if rel is not None
                ],
                "activeOutlinePath": self.vault_rel_path(raw.get("activeOutlinePath")) or "",
                "outlineScope": raw.get("outlineScope") if isinstance(raw.get("outlineScope"), dict) else None,
                "selectedOutlineNodeIds": [str(x) for x in (raw.get("selectedOutlineNodeIds") or []) if x],
                "mode": str(raw.get("mode") or "agent")} if vault_root is not None else {}),
            # 리서치가 새로 등록한 레퍼런스(rs_ref_import)를 작업대에 켤 때 라이브러리 폴더를 안다
            "referencesRoot": str(ref_root) if ref_root else None,
            "scope": scope,
            "selection": list(raw.get("selection") or []),
            # 사용자가 지금 보고 있는 리소스 뷰어(PDF · 이미지)와 화면 마크 — "지금 이 페이지" · "②번 마크" 를 풀 때 쓴다
            "activeResourceViewer": self._viewer_state(raw.get("activeResourceViewer")),
            "resourceMarks": self._marks_state(raw.get("resourceMarks")),
            "designatedDocId": designated,
            "adoptedDocs": adopted,
            "projectDocs": project_docs,
            # 레퍼런스는 라이브러리 폴더를 가리킨다 (vdoc 이 아니다). pinIds 가 없으면(None) 핀 전부, 목록이면 그 핀만.
            "references": [
                {"refId": r.get("refId"), "title": r.get("title"), "dir": self._ref_dir(str(r.get("refId") or ""), ref_root),
                 "pinIds": None if r.get("pinIds") is None else [str(x) for x in r.get("pinIds") or []],
                 "layers": {str(k): bool(v) for k, v in (r.get("layers") or {}).items()},
                 # 사용자가 확정한 해석 카드 (프로젝트 바인딩) — AI 는 다시 해석하지 않고 따른다
                 "consensus": consensus.get(str(r.get("refId") or ""), [])}
                for r in (raw.get("references") or []) if isinstance(r, dict) and r.get("refId")
            ],
        }
        self.store.set_workbench(session_id, state)
        return Workbench.from_state(state)

    @classmethod
    def _viewer_state(cls, raw: Any) -> Optional[dict[str, Any]]:
        if not isinstance(raw, dict):
            return None
        path = str(raw.get("path") or "").replace("\\", "/").strip()
        if not path:
            return None

        def _int(v: Any) -> Optional[int]:
            try:
                return int(v) if v is not None else None
            except (TypeError, ValueError):
                return None

        return {"path": path, "kind": str(raw.get("kind") or ""),
                "activePage": _int(raw.get("activePage")), "totalPages": _int(raw.get("totalPages"))}

    @staticmethod
    def _marks_state(raw: Any) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in raw if isinstance(raw, list) else []:
            if not isinstance(m, dict):
                continue
            bbox = m.get("bbox")
            out.append({
                "id": str(m.get("id") or ""),
                "author": "ai" if m.get("author") == "ai" else "user",
                "index": m.get("index"),
                "page": m.get("page"),
                "bbox": [int(round(float(x))) for x in bbox][:4] if isinstance(bbox, list) and len(bbox) >= 4 else None,
                "label": str(m.get("label") or "")[:80],
                "note": str(m.get("note") or "")[:200] or None,
                "quoteText": str(m.get("quoteText") or "")[:240] or None,
            })
            if len(out) >= 24:
                break
        return out

    def clear_workbench(self, session_id: str) -> None:
        self.store.set_workbench(session_id, None)

    def brief(self, state: MountState) -> str:
        ix = state.index
        msg = packs.data("resource:messages.json")["brief"]
        return msg["head"] + build_map(ix) + msg["tail"]

    def coverage(
        self,
        state: MountState,
        conversation_ids: list[str],
        windows: list[tuple[float, float]],
        subset: Optional[Iterable[str]] = None,
    ) -> Coverage:
        reads = self.store.reads(conversation_ids=conversation_ids, windows=windows)
        return coverage(state.index, reads, subset=subset)

    def shutdown_session(self, session_id: str) -> None:
        self.unmount(session_id)


def nudge_message(cov: Coverage, limit: int = 30) -> str:
    """'전체' 를 요구한 작업인데 덜 읽고 끝냈을 때 이어 읽게 하는 메시지."""
    msg = "resource:messages.json"
    return packs.message(msg, "coverageNudgeHead") + cov.render(limit=limit) + packs.message(msg, "coverageNudgeTail")
