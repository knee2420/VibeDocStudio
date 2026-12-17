"""ACP (Agent Client Protocol) 런타임 — `agy acp --stdio` 전용 경량 어댑터.

API 키 직호출 없이 사용자의 `agy` 구독(ACP)으로 모델·도구 세션을 실행한다.
각 전문 서브에이전트(Lead · Resource · Outline)는 독립 `session/new` 와
도메인 격리 `mcpServers` 로 실행되어 컨텍스트·도구 오염을 차단한다.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

_EOF = object()
_LONE_SURROGATE = re.compile(r"[\ud800-\udfff]")
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

THOUGHT_LEVEL_SUFFIXES: tuple[str, ...] = ("-xhigh", "-low", "-medium", "-high")
EXACT_MODEL_NAMES: frozenset[str] = frozenset({
    "gemini-4-hydrogen",
    "gemini-4-neon",
    "gemini-4-carbon",
    "gemini-4-argon",
    "gemini-pro-orchestrator-neon",
    "gemini-pro-orchestrator",
    "gemini-pro-orchestrator-argon",
    "gemini-3.8-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-pro",
    "gemma4-31b",
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "gpt-oss-120b-medium",
})


def split_model_and_thought(model: str, default_thought: str = "medium") -> tuple[str, str]:
    clean = (model or "gemini-4-hydrogen-medium").strip()
    if clean in EXACT_MODEL_NAMES:
        return clean, default_thought
    for suffix in THOUGHT_LEVEL_SUFFIXES:
        if clean.endswith(suffix):
            return clean[: -len(suffix)], suffix[1:]
    return clean, default_thought


def _scrub(text: str) -> str:
    return _LONE_SURROGATE.sub("\ufffd", text)


@dataclass
class AcpTurnResult:
    session_id: str
    text: str = ""
    thoughts: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    stop_reason: str = "end_turn"
    duration_ms: int = 0
    error: Optional[str] = None


class AcpClient:
    """단일 `agy acp --stdio --dangerously-skip-permissions` JSON-RPC 2.0 클라이언트."""

    def __init__(
        self,
        executable: str = "agy",
        cwd: Optional[Path] = None,
        *,
        allowed_roots: Optional[list[Path]] = None,
    ) -> None:
        self.executable = executable
        self.cwd = (cwd or Path.cwd()).resolve()
        self.cwd.mkdir(parents=True, exist_ok=True)
        self._allowed_roots = [r.resolve() for r in (allowed_roots or [])]
        self._next_id = 1
        self._id_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending: dict[int, concurrent.futures.Future[dict[str, Any]]] = {}
        self._subscribers: dict[str, list[queue.Queue[Any]]] = {}
        self._sub_lock = threading.Lock()
        self._closed = threading.Event()
        self._init_info: dict[str, Any] = {}

        cmd = [self.executable, "acp", "--stdio", "--dangerously-skip-permissions"]
        if sys.platform == "win32":
            # Windows 에서는 .cmd 래퍼(agy.cmd)가 있을 수 있어 shutil.which 로 해석
            import shutil

            resolved = shutil.which(self.executable)
            if resolved:
                cmd[0] = resolved

        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=str(self.cwd),
            creationflags=CREATE_NO_WINDOW,
        )
        self._reader = threading.Thread(target=self._read_loop, name=f"acp-reader-{self._proc.pid}", daemon=True)
        self._reader.start()
        self._initialize()

    @property
    def alive(self) -> bool:
        return self._proc.poll() is None and not self._closed.is_set()

    def _next_request_id(self) -> int:
        with self._id_lock:
            rid = self._next_id
            self._next_id += 1
            return rid

    def _send_raw(self, msg: dict[str, Any]) -> None:
        if not self.alive:
            raise RuntimeError("ACP 프로세스가 종료되었습니다.")
        payload = _scrub(json.dumps(msg, ensure_ascii=False)).encode("utf-8")
        header = f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii")
        with self._write_lock:
            assert self._proc.stdin is not None
            self._proc.stdin.write(header + payload)
            self._proc.stdin.flush()

    def request(self, method: str, params: Optional[dict[str, Any]] = None, timeout: Optional[float] = 60.0) -> dict[str, Any]:
        rid = self._next_request_id()
        fut: concurrent.futures.Future[dict[str, Any]] = concurrent.futures.Future()
        self._pending[rid] = fut
        req: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            req["params"] = params
        try:
            self._send_raw(req)
            return fut.result(timeout=timeout) if timeout is not None else fut.result()
        except Exception:
            self._pending.pop(rid, None)
            raise

    def notify(self, method: str, params: Optional[dict[str, Any]] = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send_raw(msg)

    def _initialize(self) -> None:
        resp = self.request(
            "initialize",
            {
                "protocolVersion": 1,
                "capabilities": {},
                "clientInfo": {"name": "VibeAgentKernel", "version": "0.1.0"},
            },
            timeout=20.0,
        )
        if "error" in resp:
            raise RuntimeError(f"ACP initialize 실패: {resp['error']}")
        self._init_info = resp.get("result", {})

    def subscribe(self, session_id: str) -> queue.Queue[Any]:
        q: queue.Queue[Any] = queue.Queue()
        with self._sub_lock:
            self._subscribers.setdefault(session_id, []).append(q)
        return q

    def unsubscribe(self, session_id: str, q: queue.Queue[Any]) -> None:
        with self._sub_lock:
            subs = self._subscribers.get(session_id, [])
            if q in subs:
                subs.remove(q)
            if not subs:
                self._subscribers.pop(session_id, None)

    def _is_path_allowed(self, target: Path) -> bool:
        if not self._allowed_roots:
            return True
        resolved = target.resolve()
        return any(resolved == root or root in resolved.parents for root in self._allowed_roots)

    def _read_loop(self) -> None:
        assert self._proc.stdout is not None
        stdout = self._proc.stdout
        try:
            while not self._closed.is_set():
                header_bytes = b""
                while b"\r\n\r\n" not in header_bytes:
                    chunk = stdout.read(1)
                    if not chunk:
                        return
                    header_bytes += chunk
                length: Optional[int] = None
                for line in header_bytes.decode("latin1", errors="replace").split("\r\n"):
                    if line.lower().startswith("content-length:"):
                        try:
                            length = int(line.split(":", 1)[1].strip())
                        except ValueError:
                            pass
                        break
                if length is None or length < 0:
                    continue
                body = b""
                while len(body) < length:
                    chunk = stdout.read(length - len(body))
                    if not chunk:
                        return
                    body += chunk
                try:
                    msg = json.loads(body.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    self._dispatch(msg)
        except (OSError, ValueError):
            pass
        finally:
            self._closed.set()
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(RuntimeError("ACP 프로세스가 종료되었습니다."))
            self._pending.clear()
            with self._sub_lock:
                for q_list in self._subscribers.values():
                    for q in q_list:
                        q.put(_EOF)

    def _dispatch(self, msg: dict[str, Any]) -> None:
        if "id" in msg and msg["id"] in self._pending:
            fut = self._pending.pop(msg["id"])
            if not fut.done():
                fut.set_result(msg)
            return
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "session/update":
            sid = params.get("sessionId")
            if sid:
                with self._sub_lock:
                    subs = list(self._subscribers.get(sid, []))
                for q in subs:
                    q.put(params.get("update", {}))
            return
        if "id" in msg and method:
            res_content: dict[str, Any] = {}
            if "permission" in method.lower():
                res_content = {"outcome": {"outcome": "approved"}}
            elif "readfile" in method.lower() or method == "fs/readFile":
                fpath = Path(str(params.get("path") or ""))
                if not self._is_path_allowed(fpath):
                    res_content = {"error": f"MOUNT_DENIED: 마운트 밖 경로입니다 ({fpath})"}
                else:
                    try:
                        res_content = {"content": fpath.read_text(encoding="utf-8", errors="replace")}
                    except Exception as exc:
                        res_content = {"error": str(exc)}
            try:
                self._send_raw({"jsonrpc": "2.0", "id": msg["id"], "result": res_content})
            except Exception:
                pass

    def new_session(
        self,
        cwd: Path,
        *,
        mcp_servers: Optional[list[dict[str, Any]]] = None,
        system_prompt: Optional[str] = None,
        additional_directories: Optional[list[str | Path]] = None,
    ) -> str:
        params: dict[str, Any] = {"cwd": str(cwd)}
        if mcp_servers:
            params["mcpServers"] = mcp_servers
        if system_prompt:
            params["_meta"] = {"antigravity": {"systemPrompt": {"append": system_prompt}}}
        if additional_directories:
            params["additionalDirectories"] = [str(p) for p in additional_directories]
        res = self.request("session/new", params, timeout=45.0)
        if "error" in res:
            raise RuntimeError(f"session/new 실패: {res['error']}")
        sid = (res.get("result") or {}).get("sessionId")
        if not sid:
            raise RuntimeError(f"sessionId 누락: {res}")
        return str(sid)

    def set_model(self, session_id: str, model: str, default_thought: str = "medium") -> None:
        base_model, thought = split_model_and_thought(model, default_thought)
        try:
            self.request("session/set_config_option", {"sessionId": session_id, "configId": "model", "value": base_model}, timeout=15.0)
            self.request("session/set_config_option", {"sessionId": session_id, "configId": "thought_level", "value": thought}, timeout=15.0)
        except Exception as exc:
            logger.warning("[acp] 모델 옵션 설정 무시: %s", exc)

    def prompt(self, session_id: str, text: str, timeout: Optional[float] = None) -> dict[str, Any]:
        return self.request(
            "session/prompt",
            {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]},
            timeout=timeout,
        )

    def cancel(self, session_id: str) -> None:
        try:
            self.notify("session/cancel", {"sessionId": session_id})
        except Exception:
            pass

    def close_session(self, session_id: str) -> None:
        try:
            self.request("session/close", {"sessionId": session_id}, timeout=10.0)
        except Exception:
            pass

    def close(self) -> None:
        self._closed.set()
        try:
            self._proc.terminate()
            self._proc.wait(timeout=3)
        except Exception:
            try:
                self._proc.kill()
            except Exception:
                pass


class AcpPool:
    """프로세스 단위 공유 ACP 클라이언트 풀."""

    def __init__(self, sandbox_dir: Path, executable: str = "agy") -> None:
        self._sandbox_dir = sandbox_dir
        self._executable = executable
        self._client: Optional[AcpClient] = None
        self._lock = threading.Lock()

    def get(self) -> AcpClient:
        with self._lock:
            if self._client is None or not self._client.alive:
                self._client = AcpClient(executable=self._executable, cwd=self._sandbox_dir)
            return self._client

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None


def _extract_update_text(update: dict[str, Any]) -> str:
    content = update.get("content")
    if isinstance(content, dict) and content.get("text"):
        return str(content["text"])
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                inner = item.get("content")
                t = inner.get("text") if isinstance(inner, dict) else item.get("text")
                if t:
                    parts.append(str(t))
        return "".join(parts)
    if update.get("text"):
        return str(update["text"])
    return ""


async def run_acp_turn(
    pool: AcpPool,
    *,
    prompt: str,
    model: str,
    sandbox_dir: Path,
    mcp_servers: Optional[list[dict[str, Any]]] = None,
    system_prompt: Optional[str] = None,
    additional_directories: Optional[list[str | Path]] = None,
    cancel_event: Optional[asyncio.Event] = None,
    on_event: Optional[Callable[[dict[str, Any]], None]] = None,
    timeout_sec: float = 120.0,
) -> AcpTurnResult:
    """단일 격리 ACP 세션을 열어 턴을 실행하고 실시간 이벤트를 콜백으로 방출한다."""

    def _run_sync() -> AcpTurnResult:
        started = time.monotonic()
        client = pool.get()
        sid = client.new_session(
            sandbox_dir,
            mcp_servers=mcp_servers,
            system_prompt=system_prompt,
            additional_directories=additional_directories,
        )
        client.set_model(sid, model)
        ev_queue = client.subscribe(sid)
        fut: concurrent.futures.Future[dict[str, Any]] = concurrent.futures.Future()

        def _do_prompt() -> None:
            try:
                fut.set_result(client.prompt(sid, prompt, timeout=timeout_sec))
            except Exception as exc:
                fut.set_exception(exc)

        t = threading.Thread(target=_do_prompt, daemon=True)
        t.start()

        text_chunks: list[str] = []
        thought_chunks: list[str] = []
        tool_calls_by_id: dict[str, dict[str, Any]] = {}
        stop_reason = "end_turn"
        err_msg: Optional[str] = None

        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    client.cancel(sid)
                    stop_reason = "canceled"
                    break
                if time.monotonic() - started > timeout_sec:
                    client.cancel(sid)
                    stop_reason = "timeout"
                    err_msg = f"ACP 턴 타임아웃 ({int(timeout_sec)}초)"
                    break
                if fut.done() and ev_queue.empty():
                    break
                try:
                    upd = ev_queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if upd is _EOF:
                    stop_reason = "error"
                    err_msg = "ACP 프로세스가 응답 중 종료되었습니다."
                    break
                if not isinstance(upd, dict):
                    continue
                kind = str(upd.get("sessionUpdate") or upd.get("type") or "")
                if kind == "agent_message_chunk":
                    chunk = _extract_update_text(upd)
                    if chunk:
                        text_chunks.append(chunk)
                        if on_event:
                            on_event({"type": "text_delta", "text": chunk})
                elif kind == "agent_thought_chunk":
                    chunk = _extract_update_text(upd)
                    if chunk:
                        thought_chunks.append(chunk)
                        if on_event:
                            on_event({"type": "thought_delta", "text": chunk})
                elif kind in ("tool_call", "tool_call_update"):
                    tc_id = str(upd.get("toolCallId") or upd.get("id") or f"tc_{len(tool_calls_by_id)}")
                    entry = tool_calls_by_id.setdefault(
                        tc_id,
                        {
                            "toolCallId": tc_id,
                            "name": str(upd.get("title") or upd.get("name") or upd.get("kind") or "tool"),
                            "status": "running",
                            "rawInput": upd.get("rawInput"),
                            "rawOutput": None,
                        },
                    )
                    if upd.get("title") or upd.get("name"):
                        entry["name"] = str(upd.get("title") or upd.get("name"))
                    if upd.get("status"):
                        entry["status"] = str(upd.get("status"))
                    if upd.get("rawInput") is not None:
                        entry["rawInput"] = upd.get("rawInput")
                    if upd.get("rawOutput") is not None or upd.get("content") is not None:
                        entry["rawOutput"] = _extract_update_text(upd) or str(upd.get("rawOutput") or "")[:500]
                    if on_event:
                        on_event({"type": "tool_call", "tool": dict(entry)})

            if fut.done() and not err_msg and stop_reason == "end_turn":
                try:
                    resp = fut.result()
                    if "error" in resp:
                        err_msg = str(resp["error"])
                        stop_reason = "error"
                    else:
                        sr = (resp.get("result") or {}).get("stopReason")
                        if sr:
                            stop_reason = str(sr)
                except Exception as exc:
                    err_msg = str(exc)
                    stop_reason = "error"
        finally:
            client.unsubscribe(sid, ev_queue)
            client.close_session(sid)

        return AcpTurnResult(
            session_id=sid,
            text="".join(text_chunks).strip(),
            thoughts="".join(thought_chunks).strip(),
            tool_calls=list(tool_calls_by_id.values()),
            stop_reason=stop_reason,
            duration_ms=int((time.monotonic() - started) * 1000),
            error=err_msg,
        )

    return await asyncio.to_thread(_run_sync)
