"""Pydantic AI `Model` 어댑터 (`AcpModel`) — 100% agy ACP 경유 추론."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.settings import ModelSettings

from ..acp_runtime import AcpPool, run_acp_turn


def _flatten_messages(messages: list[ModelMessage]) -> tuple[str, str]:
    sys_parts: list[str] = []
    body_parts: list[str] = []
    for msg in messages:
        if isinstance(msg, ModelRequest):
            inst = getattr(msg, "instructions", None)
            if inst:
                sys_parts.append(str(inst))
            for part in msg.parts:
                kind = getattr(part, "part_kind", "")
                content = getattr(part, "content", None)
                if not content:
                    continue
                if kind == "system-prompt":
                    sys_parts.append(str(content))
                else:
                    body_parts.append(str(content))
        else:
            for part in getattr(msg, "parts", []):
                content = getattr(part, "content", None)
                if content:
                    body_parts.append(str(content))
    return "\n\n".join(sys_parts), "\n\n".join(body_parts)


class AcpModel(Model):
    """Pydantic AI `Agent` 가 API 키 대신 `agy acp` 구독으로 추론하도록 연결하는 커스텀 Model."""

    def __init__(
        self,
        pool: AcpPool,
        *,
        model_name: str = "gemini-3.8-flash-low",
        sandbox_dir: Path,
        cancel_event: Optional[asyncio.Event] = None,
        timeout_sec: float = 45.0,
    ) -> None:
        super().__init__()
        self._pool = pool
        self._model_name = model_name
        self._sandbox_dir = sandbox_dir
        self._cancel_event = cancel_event
        self._timeout_sec = timeout_sec

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def system(self) -> str:
        return "agy-acp"

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        sys_prompt, prompt_text = _flatten_messages(messages)
        res = await run_acp_turn(
            self._pool,
            prompt=prompt_text,
            model=self._model_name,
            sandbox_dir=self._sandbox_dir,
            mcp_servers=[],
            system_prompt=sys_prompt or None,
            cancel_event=self._cancel_event,
            timeout_sec=self._timeout_sec,
        )
        return ModelResponse(parts=[TextPart(content=res.text or "")], model_name=self._model_name)
