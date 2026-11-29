"""볼트 지식 덱 저장 어댑터 — 덱 본체가 볼트 안의 폴더다.

    <볼트>/<원본이 있는 디렉토리>/<이름>.kdeck/
        kdeck.json        연결 정보 (덱 id · 원본 · 사용 ON/OFF · 상태 요약) — 사람이 보고 옮길 수 있다
        build/            색인 결과 (pipeline.writer 가 쓴다: deck.json · cards/ · sections/ · …)

- 원본 경로는 덱 폴더의 부모 디렉토리 기준 상대 경로로 적는다 → 원본과 덱 폴더를 함께 옮기면 그대로 이어진다.
- 서버 목록(`LocalDeckRegistry`)은 화면용 색인일 뿐이다. 볼트 스캔(`VaultDeckService.scan`)이 폴더를 다시 읽어 맞춘다.
- 볼트 밖(studio v1) 덱은 예전처럼 `FsDeckFiles` 가 서버 폴더에 둔다.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from app.core.storage.atomic_json import read_json, write_json

from ..models import KnowledgeDeck
from ..ports import DeckFiles, DeckRegistry
from ..vault_paths import (
    BUILD_DIR,
    KDECK_SUFFIX,
    LINK_FILE,
    link_payload,
    sources_relative_to_parent,
)

#: 볼트 스캔에서 내려가지 않는 폴더
_SKIP_DIRS = {".git", ".obsidian", ".trash", "node_modules", ".vibe", "__pycache__"}

VaultRoots = Callable[[str], Optional[str]]


def vault_root_path(vault_roots: Optional[VaultRoots], vault_id: str) -> Optional[Path]:
    if not vault_id or vault_roots is None:
        return None
    try:
        raw = vault_roots(vault_id)
    except Exception:  # 없는 볼트
        return None
    if not raw:
        return None
    root = Path(raw)
    return root.resolve() if root.is_dir() else None


class VaultDeckFiles:
    """`DeckFiles` 포트 — 볼트 덱은 `<덱 폴더>/build`, 그 밖은 서버 폴더."""

    def __init__(self, fallback: DeckFiles, registry: DeckRegistry, vault_roots: Optional[VaultRoots]) -> None:
        self._fallback = fallback
        self._registry = registry
        self._vault_roots = vault_roots
        self._known: dict[str, tuple[str, str]] = {}
        self._lock = threading.Lock()

    # --- 위치 ------------------------------------------------------------------------

    def vault_root(self, vault_id: str) -> Optional[Path]:
        return vault_root_path(self._vault_roots, vault_id)

    def scan(self, vault_id: str) -> list[tuple[str, dict[str, Any]]]:
        root = self.vault_root(vault_id)
        if root is None:
            return []
        found: list[tuple[str, dict[str, Any]]] = []
        for dirpath, dirnames, _files in os.walk(root):
            keep = []
            for name in dirnames:
                if name in _SKIP_DIRS or name.endswith(".building") or name.endswith(".old"):
                    continue
                if name.lower().endswith(KDECK_SUFFIX):
                    folder = Path(dirpath) / name
                    link = self.read_link(folder)
                    if link is not None:
                        found.append((folder.relative_to(root).as_posix(), link))
                    continue  # 덱 폴더 안은 내려가지 않는다
                keep.append(name)
            dirnames[:] = keep
        return sorted(found)

    def remember(self, deck: KnowledgeDeck) -> None:
        with self._lock:
            if deck.in_vault:
                self._known[deck.id] = (deck.vault_id, deck.vault_dir)
            else:
                self._known.pop(deck.id, None)

    def forget(self, deck_id: str) -> None:
        with self._lock:
            self._known.pop(deck_id, None)

    def _vault_location(self, deck_id: str) -> Optional[tuple[str, str]]:
        with self._lock:
            hit = self._known.get(deck_id)
        if hit is not None:
            return hit
        deck = self._registry.find_deck(deck_id)
        if deck is None or not deck.in_vault:
            return None
        self.remember(deck)
        return deck.vault_id, deck.vault_dir

    def folder(self, deck_id: str) -> Optional[Path]:
        """볼트 덱 폴더(`…/이름.kdeck`). 볼트 덱이 아니거나 볼트를 못 찾으면 None."""
        loc = self._vault_location(deck_id)
        if loc is None:
            return None
        root = vault_root_path(self._vault_roots, loc[0])
        if root is None:
            return None
        return root / loc[1]

    def deck_dir(self, deck_id: str) -> Path:
        folder = self.folder(deck_id)
        if folder is not None:
            return folder / BUILD_DIR
        return self._fallback.deck_dir(deck_id)

    def remove(self, deck_id: str) -> None:
        folder = self.folder(deck_id)
        if folder is not None:
            for target in (folder, folder.with_name(folder.name + ".building")):
                if target.exists():
                    shutil.rmtree(target, ignore_errors=True)
            self.forget(deck_id)
            return
        self._fallback.remove(deck_id)

    # --- 연결 정보 ---------------------------------------------------------------------

    def write_link(self, deck: KnowledgeDeck) -> None:
        if not deck.in_vault:
            return
        folder = self.folder(deck.id)
        if folder is None:
            return
        payload = link_payload(deck, sources_relative_to_parent(deck))
        path = folder / LINK_FILE
        if read_json(path, default=None) == payload:
            return  # 같은 내용이면 볼트 파일을 건드리지 않는다 (탐색기 감시 이벤트가 몰리지 않게)
        folder.mkdir(parents=True, exist_ok=True)
        write_json(path, payload)

    @staticmethod
    def read_link(folder: Path) -> Optional[dict[str, Any]]:
        try:
            data = json.loads((folder / LINK_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("id") else None


class VaultMirroringRegistry:
    """`DeckRegistry` 포트 데코레이터 — 볼트 덱이 바뀌면 덱 폴더의 `kdeck.json` 도 맞춘다.

    색인 작업(`IndexJobRunner`)은 볼트를 모른다. 상태가 바뀔 때마다 목록에 쓰므로, 여기서 볼트 쪽 연결 정보를
    따라 쓴다 (진행률처럼 자주 바뀌는 값은 연결 정보에 없어서 실제 파일 쓰기는 상태가 바뀔 때만 일어난다).
    """

    def __init__(self, inner: DeckRegistry, files: VaultDeckFiles) -> None:
        self._inner = inner
        self._files = files

    def list_decks(self, project_id: str) -> list[KnowledgeDeck]:
        return self._inner.list_decks(project_id)

    def get_deck(self, project_id: str, deck_id: str) -> Optional[KnowledgeDeck]:
        return self._inner.get_deck(project_id, deck_id)

    def find_deck(self, deck_id: str) -> Optional[KnowledgeDeck]:
        return self._inner.find_deck(deck_id)

    def upsert_deck(self, project_id: str, deck: KnowledgeDeck) -> None:
        self._inner.upsert_deck(project_id, deck)
        if deck.in_vault:
            self._files.remember(deck)
            try:
                self._files.write_link(deck)
            except OSError:
                pass  # 읽기 전용 볼트 등 — 목록은 이미 저장됐다

    def delete_deck(self, project_id: str, deck_id: str) -> bool:
        return self._inner.delete_deck(project_id, deck_id)


__all__ = ["VaultDeckFiles", "VaultMirroringRegistry", "vault_root_path"]
