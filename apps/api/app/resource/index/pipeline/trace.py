"""구조화 계측 · Trace 수집기 — 지식 덱 파이프라인 전 단계의 타이밍 · 지표 · 판정 근거를 기록한다.

산출물:
- `<deck_dir>/trace.jsonl`  단계별 상세 이벤트 (측량 · 린터 판정 · 경고 · 샘플 근거)
- `<deck_dir>/metrics.json` 집계 요약 (계층 커버리지 · bbox 정합성 · 노이즈 제거량 · LLM 사용량)
"""
from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


@dataclass
class TraceEvent:
    stage: str
    event: str
    ts: str
    ms: float = 0.0
    metrics: dict[str, Any] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ts": self.ts,
            "stage": self.stage,
            "event": self.event,
        }
        if self.ms:
            out["ms"] = round(self.ms, 2)
        if self.metrics:
            out["metrics"] = self.metrics
        if self.details:
            out["details"] = self.details
        if self.warnings:
            out["warnings"] = self.warnings
        return out


class PipelineTracer:
    """스레드 안전한 파이프라인 계측기."""

    def __init__(self, deck_id: str, title: str = "") -> None:
        self.deck_id = deck_id
        self.title = title
        self._started = time.perf_counter()
        self._lock = threading.Lock()
        self._events: list[TraceEvent] = []
        self._stage_metrics: dict[str, dict[str, Any]] = {}
        self._stage_ms: dict[str, float] = {}
        self._warnings: list[str] = []

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="milliseconds")

    def record(
        self,
        stage: str,
        event: str,
        *,
        ms: float = 0.0,
        metrics: dict[str, Any] | None = None,
        details: dict[str, Any] | None = None,
        warnings: list[str] | None = None,
    ) -> None:
        ev = TraceEvent(
            stage=stage,
            event=event,
            ts=self._now_iso(),
            ms=ms,
            metrics=dict(metrics or {}),
            details=dict(details or {}),
            warnings=list(warnings or []),
        )
        with self._lock:
            self._events.append(ev)
            if metrics:
                self._stage_metrics.setdefault(stage, {}).update(metrics)
            if event in ("end", "error") or ms > 0:
                self._stage_ms[stage] = round(self._stage_ms.get(stage, 0.0) + ms, 2)
            if warnings:
                self._warnings.extend(warnings)

    @contextmanager
    def span(self, stage: str, *, details: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        """단계 실행 시간을 자동 측정한다. yield 된 bag 에 metrics / warnings 를 채우면 종료 시 기록."""
        bag: dict[str, Any] = {"metrics": {}, "details": dict(details or {}), "warnings": []}
        t0 = time.perf_counter()
        self.record(stage, "start", details=details)
        try:
            yield bag
        except Exception as exc:
            ms = (time.perf_counter() - t0) * 1000.0
            self.record(stage, "error", ms=ms, details={**bag["details"], "error": str(exc)[:400]}, warnings=bag["warnings"])
            raise
        else:
            ms = (time.perf_counter() - t0) * 1000.0
            self.record(stage, "end", ms=ms, metrics=bag["metrics"], details=bag["details"], warnings=bag["warnings"])

    def events(self) -> list[dict[str, Any]]:
        with self._lock:
            return [e.to_dict() for e in self._events]

    def summary(self) -> dict[str, Any]:
        with self._lock:
            return {
                "deckId": self.deck_id,
                "title": self.title,
                "totalMs": round((time.perf_counter() - self._started) * 1000.0, 2),
                "stageMs": dict(self._stage_ms),
                "stages": {k: dict(v) for k, v in self._stage_metrics.items()},
                "warnings": list(self._warnings),
                "eventCount": len(self._events),
            }

    def write(self, deck_dir: Path) -> None:
        deck_dir.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(ev, ensure_ascii=False) for ev in self.events()]
        (deck_dir / "trace.jsonl").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        (deck_dir / "metrics.json").write_text(
            json.dumps(self.summary(), ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
