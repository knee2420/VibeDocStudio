"""agy CLI 단발 실행 (`--output-format json`, 프롬프트는 stdin) — 작업 폴더를 지정할 수 있는 얇은 실행기.

단발 호출(지식 카드 보강 · 서식 시맨틱 정밀화 · 벤치마크 비교군)은 모두 이 실행기 하나를 쓴다.
호출하는 쪽이 빈 샌드박스 폴더를 cwd 로 넘기면 agy 내장 도구가 사용자 파일을 건드리지 않는다.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from app.core.process_tree import CREATE_NO_WINDOW, popen_tree

from ..models import OneShotResult

logger = logging.getLogger(__name__)

_EFFORT_SUFFIXES = ("-xhigh", "-high", "-medium", "-low")
_EFFORT_SWAP_BASES = frozenset({
    "gemini-4-hydrogen",
    "gemini-4-neon",
    "gemini-4-carbon",
    "gemini-4-argon",
    "gemini-3.8-flash",
    "claude-opus-5-5",
    "claude-sonnet-5-5",
})


def resolve_model_and_effort(model: str, effort: Optional[str]) -> tuple[str, Optional[str]]:
    """agy CLI 는 모델 ID에 `-low/-medium/-high/-xhigh` 가 이미 들어 있으면 `--effort` 와 충돌한다.
    지원 패밀리면 접미사를 원하는 effort 로 치환하고, 그렇지 않으면 `--effort` 를 생략한다.
    """
    if not effort:
        return model, None
    lower = model.lower()
    for suffix in _EFFORT_SUFFIXES:
        if lower.endswith(suffix):
            base = model[: -len(suffix)]
            if base.lower() in _EFFORT_SWAP_BASES:
                return f"{base}-{effort}", None
            return model, None
    return model, effort


def _envelope(stdout: str) -> Optional[dict[str, Any]]:
    found = None
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict) and ("status" in msg or "response" in msg):
            found = msg
    if found is None:
        try:
            msg = json.loads(stdout)
            if isinstance(msg, dict):
                found = msg
        except ValueError:
            pass
    return found


def run_agy_print(
    prompt: str,
    *,
    executable: str,
    model: str,
    cwd: Path,
    schema: Optional[dict[str, Any]] = None,
    timeout_seconds: int = 300,
    effort: Optional[str] = None,
    extra_args: Optional[list[str]] = None,
) -> OneShotResult:
    cwd.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="kdeck_agy_"))
    try:
        prompt_file = tmp / "prompt.txt"
        prompt_file.write_text(prompt, encoding="utf-8")
        resolved_model, resolved_effort = resolve_model_and_effort(model, effort)
        cmd = [executable, "--dangerously-skip-permissions", "--disable-slash-commands", "--output-format", "json", "--model", resolved_model]
        if resolved_effort:
            cmd += ["--effort", resolved_effort]
        if schema is not None:
            schema_file = tmp / "schema.json"
            schema_file.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
            cmd += ["--json-schema", str(schema_file)]
        cmd += extra_args or []
        started = time.monotonic()
        with prompt_file.open("r", encoding="utf-8") as stdin:
            tree = popen_tree(
                cmd, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(cwd),
                text=True, encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW,
            )
            try:
                stdout, stderr = tree.proc.communicate(timeout=timeout_seconds)
            except subprocess.TimeoutExpired:
                tree.kill()
                stdout, stderr = tree.proc.communicate()
                elapsed = time.monotonic() - started
                logger.warning(
                    "[agy_print] timeout model=%s timeoutS=%d durationS=%.2f",
                    model,
                    timeout_seconds,
                    elapsed,
                )
                return OneShotResult(ok=False, error=f"timeout {timeout_seconds}s", duration_seconds=elapsed)
        duration = time.monotonic() - started
        env = _envelope(stdout)
        if env is None:
            err = (stderr or stdout or f"exit {tree.proc.returncode}")[:800]
            logger.warning(
                "[agy_print] missing_envelope model=%s rc=%s durationS=%.2f err=%s",
                model,
                tree.proc.returncode,
                duration,
                err[:200],
            )
            return OneShotResult(ok=False, error=err, duration_seconds=duration)
        usage = env.get("usage") or {}
        resp = env.get("response")
        text = resp if isinstance(resp, str) else json.dumps(resp, ensure_ascii=False) if resp is not None else ""
        status = str(env.get("status", "")).upper()
        ok = status in ("SUCCESS", "OK", "")
        result_duration = float(env.get("duration_seconds") or duration)
        num_turns = int(env.get("num_turns") or 0)
        usage_map = {
            k: int(usage.get(k) or 0)
            for k in ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens")
        }
        error_msg = "" if ok else str(env.get("error") or status)
        log_fn = logger.info if ok else logger.warning
        log_fn(
            "[agy_print] model=%s status=%s durationS=%.2f turns=%d inTok=%d outTok=%d thinkTok=%d",
            model,
            status or "OK",
            result_duration,
            num_turns,
            usage_map["input_tokens"],
            usage_map["output_tokens"],
            usage_map["thinking_tokens"],
        )
        return OneShotResult(
            ok=ok,
            response=resp,
            text=text,
            error=error_msg,
            duration_seconds=result_duration,
            num_turns=num_turns,
            usage=usage_map,
            conversation_id=str(env.get("conversation_id") or ""),
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def parse_json_text(text: str) -> Any:
    """모델이 코드펜스 · 머리말을 붙여도 첫 JSON 객체를 꺼낸다. 잘린 JSON 배열에서는 완성된 객체만 회수한다."""
    if not text:
        return None
    body = text.strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[1] if "\n" in body else ""
        body = body.rsplit("```", 1)[0].strip()
    try:
        return json.loads(body)
    except ValueError:
        pass

    # 바깥쪽 첫 등장 괄호 순서대로 파싱 시도 (`{"cards": [...]}` 가 `[...]` 보다 먼저 나오면 객체 우선)
    pairs = sorted(
        (("{", "}", body.find("{")), ("[", "]", body.find("["))),
        key=lambda x: x[2] if x[2] >= 0 else 10**9,
    )
    for open_ch, close_ch, start in pairs:
        if start < 0:
            continue
        end = body.rfind(close_ch)
        if end > start:
            try:
                return json.loads(body[start:end + 1])
            except ValueError:
                continue

    # 출력이 토큰 한도로 중간에 잘린 경우: 완성된 `{"segmentId": ...}` 카드 객체만 부분 회수
    recovered = recover_partial_json_objects(body, required_key="segmentId")
    if recovered:
        return {"cards": recovered}
    return None


def recover_partial_json_objects(text: str, *, required_key: str = "segmentId") -> list[dict[str, Any]]:
    """잘린 JSON 문자열 안에서 문법적으로 완결된 JSON 객체들만 `raw_decode` 로 회수한다."""
    decoder = json.JSONDecoder()
    out: list[dict[str, Any]] = []
    idx = 0
    n = len(text)
    marker = f'"{required_key}"'
    while idx < n:
        hit = text.find(marker, idx)
        if hit < 0:
            break
        brace = text.rfind("{", idx, hit)
        if brace < 0:
            idx = hit + len(marker)
            continue
        try:
            obj, end = decoder.raw_decode(text, brace)
            if isinstance(obj, dict) and required_key in obj:
                out.append(obj)
                idx = end
                continue
        except ValueError:
            pass
        idx = hit + len(marker)
    return out
