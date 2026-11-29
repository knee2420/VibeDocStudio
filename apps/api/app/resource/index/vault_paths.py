"""볼트 지식 덱 경로 규칙 (순수 함수) — 덱 폴더 이름 · 연결 정보 본문 · 원본 상대 경로.

어댑터(`adapters.vault_store`)와 유스케이스(`use_cases.vault_decks`)가 함께 쓴다.
"""
from __future__ import annotations

from typing import Any

from .models import KnowledgeDeck

#: 덱 폴더 확장자 · 연결 정보 파일 · 색인 결과 하위 폴더
KDECK_SUFFIX = ".kdeck"
LINK_FILE = "kdeck.json"
BUILD_DIR = "build"
LINK_SCHEMA = "kdeck-link/1"


def link_payload(deck: KnowledgeDeck, sources_rel: list[str]) -> dict[str, Any]:
    """`kdeck.json` 본문 — 자주 바뀌는 진행률은 넣지 않는다 (볼트 파일 쓰기가 몰리지 않게)."""
    return {
        "schema": LINK_SCHEMA,
        "id": deck.id,
        "title": deck.title,
        "sources": sources_rel,
        "stamps": deck.source_stamps,
        "enabled": deck.is_checked,
        "depth": deck.depth,
        "status": deck.status if deck.status in ("ready", "failed", "cancelled") else "indexing",
        "builtAt": deck.built_at,
        "tags": deck.tags,
        "selectedSections": deck.selected_sections,
        "stat": deck.stat.to_dict(),
        "qualityPassed": bool((deck.quality or {}).get("passed")),
        "createdAt": deck.created_at,
    }


def sources_relative_to_parent(deck: KnowledgeDeck) -> list[str]:
    """볼트 상대 원본 경로 → 덱 폴더 부모 기준 상대 경로 (`a/b/RFP.pdf` + `a/b/RFP.kdeck` → `RFP.pdf`)."""
    parent = deck.vault_dir.rsplit("/", 1)[0] if "/" in deck.vault_dir else ""
    out = []
    for rel in deck.source_vault_paths:
        if parent and rel.startswith(parent + "/"):
            out.append(rel[len(parent) + 1:])
        elif not parent:
            out.append(rel)
        else:  # 부모 밖의 원본 — 볼트 루트 기준으로 적는다
            out.append("/" + rel)
    return out


def sources_from_link(vault_dir: str, sources: list[str]) -> list[str]:
    parent = vault_dir.rsplit("/", 1)[0] if "/" in vault_dir else ""
    out = []
    for raw in sources:
        s = str(raw or "").replace("\\", "/").strip()
        if not s or ".." in s.split("/"):
            continue
        if s.startswith("/"):
            out.append(s.lstrip("/"))
        else:
            out.append(f"{parent}/{s}" if parent else s)
    return out
