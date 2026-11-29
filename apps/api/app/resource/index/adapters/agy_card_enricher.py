"""`CardEnricher` 구현 — 빈 샌드박스에서 agy 단발 실행으로 카드 재료 JSON 을 받는다."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.llm.adapters.agy_print import parse_json_text, run_agy_print

logger = logging.getLogger(__name__)


class AgyCardEnricher:
    """`CardEnricher` 구현 — 빈 샌드박스에서 agy 를 돌려 카드 재료 JSON 을 받는다."""

    def __init__(self, *, executable: str, model: str, sandbox_dir: Path, timeout_seconds: int = 300) -> None:
        self.executable = executable
        self.model = model
        self.sandbox_dir = sandbox_dir
        self.timeout_seconds = timeout_seconds

    def run(self, prompt: str, schema: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
        result = run_agy_print(
            prompt,
            executable=self.executable,
            model=self.model,
            cwd=self.sandbox_dir,
            schema=schema,
            effort="low",
            timeout_seconds=self.timeout_seconds,
        )
        meta: dict[str, Any] = {"calls": 1, **result.usage, "seconds": round(result.duration_seconds, 2)}
        if not result.ok:
            logger.warning("[knowledge] agy 보강 실패: %s", result.error[:300])
            return None, meta
        data = result.response if isinstance(result.response, (dict, list)) else parse_json_text(result.text)
        if data is None and result.text:
            logger.warning(
                "[knowledge] agy 응답 JSON 파싱 실패 (len=%d, preview=%r)",
                len(result.text),
                result.text[:240],
            )
        return data, meta

    def describe_figure(self, image_path: Path, caption: str, context: str) -> tuple[str | None, dict[str, Any]]:
        """크롭된 그림 PNG 에 대해 2~3문장 시각 요약을 생성한다 (멀티모달 지원 모델용)."""
        prompt = (
            "아래 그림 파일의 핵심 구조(표 열/행, 수식, 흐름, 수치, 캡션과의 관계)를 한국어 2~3문장으로 요약하라.\n"
            f"이미지 경로: {image_path}\n"
            f"캡션: {caption}\n"
            f"주변 문맥: {context}\n"
            "JSON 객체 {\"visualSummary\": \"...\"} 만 출력하라."
        )
        schema = {
            "type": "object",
            "required": ["visualSummary"],
            "properties": {"visualSummary": {"type": "string"}},
        }
        data, meta = self.run(prompt, schema)
        if isinstance(data, dict) and isinstance(data.get("visualSummary"), str):
            return data["visualSummary"].strip(), meta
        return None, meta
