"""볼트 지식 덱 유스케이스 — 덱은 분석을 요청한 디렉토리 안의 `<이름>.kdeck/` 폴더다.

- 만들기(promote): 원본 옆(폴더면 그 폴더 안)에 덱 폴더를 만들고 색인 작업을 건다.
- 스캔(scan): 볼트의 덱 폴더를 다시 읽어 서버 목록을 맞춘다 — 폴더를 옮기거나 지우거나 `kdeck.json` 을
  손으로 고쳐도 볼트 쪽이 정본이다. 원본이 없어졌거나 바뀌었으면 함께 알려 준다.
- 사용 ON/OFF · 재색인 · 삭제(덱 폴더만 지운다, 원본은 그대로).
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Optional

from ..models import IndexJob, KnowledgeDeck
from ..ports import DeckRegistry, VaultDeckFolders
from ..vault_paths import BUILD_DIR, KDECK_SUFFIX, sources_from_link
from .decks import DeckNotFoundError
from .index_jobs import IndexJobRunner


class VaultNotFoundError(KeyError):
    pass


def vault_project_id(vault_id: str) -> str:
    """볼트 덱을 모아 두는 서버 목록 이름."""
    return f"vault-{vault_id}"


def clean_rel(raw: Any) -> Optional[str]:
    rel = str(raw or "").replace("\\", "/").strip().strip("/")
    if not rel or ".." in rel.split("/") or re.match(r"^[A-Za-z]:", rel):
        return None
    return rel


def _stamp(path: Path) -> list[int]:
    try:
        st = path.stat()
    except OSError:
        return []
    if path.is_dir():  # 폴더 원본: 안의 파일 수 · 가장 최근 수정 시각
        newest, count = 0, 0
        for dirpath, dirnames, files in os.walk(path):
            dirnames[:] = [d for d in dirnames if not d.lower().endswith(KDECK_SUFFIX)]
            for name in files:
                try:
                    newest = max(newest, (Path(dirpath) / name).stat().st_mtime_ns)
                    count += 1
                except OSError:
                    continue
        return [count, newest]
    return [int(st.st_size), int(st.st_mtime_ns)]


class VaultDeckService:
    def __init__(self, registry: DeckRegistry, folders: VaultDeckFolders, jobs: IndexJobRunner) -> None:
        self._registry = registry
        self._folders = folders
        self._jobs = jobs

    # --- 공통 --------------------------------------------------------------------------

    def _root(self, vault_id: str) -> Path:
        root = self._folders.vault_root(vault_id)
        if root is None:
            raise VaultNotFoundError(vault_id)
        return root

    def _get(self, vault_id: str, deck_id: str) -> KnowledgeDeck:
        deck = self._registry.get_deck(vault_project_id(vault_id), deck_id)
        if deck is None or not deck.in_vault:
            raise DeckNotFoundError(deck_id)
        return deck

    def describe(self, deck: KnowledgeDeck) -> dict[str, Any]:
        """목록 한 줄 + 원본 상태 (없음 · 바뀜)."""
        root = self._folders.vault_root(deck.vault_id)
        sources = []
        for idx, rel in enumerate(deck.source_vault_paths):
            path = root / rel if root else None
            exists = bool(path and path.exists())
            stamp = deck.source_stamps[idx] if idx < len(deck.source_stamps) else []
            changed = bool(exists and stamp and _stamp(path) != stamp)  # type: ignore[arg-type]
            sources.append({"path": rel, "exists": exists, "changed": changed})
        built = bool(root and (root / deck.vault_dir / BUILD_DIR / "deck.json").exists())
        return {
            **deck.to_dict(),
            "sources": sources,
            "missingSource": any(not s["exists"] for s in sources),
            "stale": any(s["changed"] for s in sources),
            "usable": built,
        }

    # --- 스캔 --------------------------------------------------------------------------

    def scan(self, vault_id: str) -> list[dict[str, Any]]:
        root = self._root(vault_id)
        pid = vault_project_id(vault_id)
        known = {d.id: d for d in self._registry.list_decks(pid)}
        seen: set[str] = set()
        out: list[KnowledgeDeck] = []
        for vault_dir, link in self._folders.scan(vault_id):
            deck_id = str(link.get("id"))
            if deck_id in seen:  # 덱 폴더를 복사해 id 가 겹치면 처음 것만 쓴다
                continue
            seen.add(deck_id)
            sources = sources_from_link(vault_dir, [str(s) for s in link.get("sources") or []])
            deck = known.get(deck_id)
            changed = False
            if deck is None:
                deck = KnowledgeDeck(id=deck_id, project_id=pid, title=str(link.get("title") or Path(vault_dir).stem),
                                     status="ready" if (root / vault_dir / BUILD_DIR / "deck.json").exists() else "failed",
                                     progress=100, depth=str(link.get("depth") or "structural"),
                                     built_at=str(link.get("builtAt") or ""),
                                     created_at=int(link.get("createdAt") or time.time() * 1000))
                deck.stage = "done" if deck.status == "ready" else "missing-build"
                changed = True
            # 볼트 쪽(폴더 위치 · kdeck.json)이 정본
            updates = {
                "vault_id": vault_id,
                "vault_dir": vault_dir,
                "source_vault_paths": sources,
                "source_paths": [str(root / s) for s in sources],
                "is_checked": bool(link.get("enabled", True)),
                "title": str(link.get("title") or deck.title),
                "tags": [str(t) for t in link.get("tags") or []],
                "selected_sections": [str(t) for t in link.get("selectedSections") or []],
                "source_stamps": [[int(v) for v in st][:2] for st in link.get("stamps") or [] if isinstance(st, list)],
            }
            for key, value in updates.items():
                if getattr(deck, key) != value:
                    setattr(deck, key, value)
                    changed = True
            if changed:
                deck.updated_at = int(time.time() * 1000)
                self._registry.upsert_deck(pid, deck)
            self._folders.remember(deck)
            out.append(deck)
        # 볼트에서 덱 폴더가 사라졌으면 목록에서도 뺀다 (색인 중인 덱은 폴더가 곧 생긴다)
        for deck_id, deck in known.items():
            if deck_id not in seen and deck.status not in ("queued", "indexing"):
                self._registry.delete_deck(pid, deck_id)
            elif deck_id not in seen:
                out.append(deck)
        return [self.describe(d) for d in out]

    # --- 만들기 · 재색인 ----------------------------------------------------------------

    def promote(self, vault_id: str, source_paths: list[str], *, title: str = "", depth: str = "structural",
                tags: Optional[list[str]] = None, language: str = "ko") -> tuple[KnowledgeDeck, IndexJob]:
        root = self._root(vault_id)
        rels = [r for r in (clean_rel(p) for p in source_paths) if r]
        if not rels:
            raise ValueError("색인할 원본 경로가 없습니다.")
        for rel in rels:
            if not (root / rel).exists():
                raise ValueError(f"원본이 볼트에 없습니다: {rel}")
            if any(part.lower().endswith(KDECK_SUFFIX) for part in rel.split("/")):
                raise ValueError("지식 덱 폴더는 다시 색인할 수 없습니다.")
        first = root / rels[0]
        # 요청한 디렉토리: 파일이면 그 파일이 있는 곳, 폴더면 그 폴더 안
        parent_rel = rels[0] if first.is_dir() else (rels[0].rsplit("/", 1)[0] if "/" in rels[0] else "")
        base = (title.strip() or (first.name if first.is_dir() else first.stem)).replace("/", "_")
        pid = vault_project_id(vault_id)
        existing = {d.vault_dir: d for d in self._registry.list_decks(pid) if d.in_vault}
        n = 1
        while True:
            name = f"{base}{KDECK_SUFFIX}" if n == 1 else f"{base}-{n}{KDECK_SUFFIX}"
            vault_dir = f"{parent_rel}/{name}" if parent_rel else name
            hit = existing.get(vault_dir)
            if hit is not None and sorted(hit.source_vault_paths) == sorted(rels):
                return self.reindex(vault_id, hit.id, depth=depth)  # 같은 원본으로 다시 만들면 재색인
            if hit is None and not (root / vault_dir).exists():
                break
            n += 1
        deck = KnowledgeDeck(project_id=pid, title=title.strip() or base, tags=list(tags or []), depth=depth,
                             vault_id=vault_id, vault_dir=vault_dir, source_vault_paths=rels,
                             source_paths=[str(root / r) for r in rels],
                             source_stamps=[_stamp(root / r) for r in rels])
        (root / vault_dir).mkdir(parents=True, exist_ok=True)
        self._folders.remember(deck)
        self._registry.upsert_deck(pid, deck)  # 연결 정보(kdeck.json)도 이때 생긴다
        return self._jobs.submit(project_id=pid, title=deck.title, source_paths=deck.source_paths, depth=depth,
                                 language=language, tags=deck.tags, deck_id=deck.id)

    def reindex(self, vault_id: str, deck_id: str, *, depth: Optional[str] = None) -> tuple[KnowledgeDeck, IndexJob]:
        root = self._root(vault_id)
        deck = self._get(vault_id, deck_id)
        if deck.status in ("queued", "indexing") and deck.job_id:
            current = self._jobs.get(deck.job_id)
            if current and not current.terminal:
                raise RuntimeError("이미 색인 중입니다.")
        missing = [r for r in deck.source_vault_paths if not (root / r).exists()]
        if missing:
            raise ValueError(f"원본이 볼트에 없습니다: {', '.join(missing)}")
        deck.source_paths = [str(root / r) for r in deck.source_vault_paths]
        deck.source_stamps = [_stamp(root / r) for r in deck.source_vault_paths]
        self._registry.upsert_deck(deck.project_id, deck)
        return self._jobs.submit(project_id=deck.project_id, title=deck.title, source_paths=deck.source_paths,
                                 depth=depth or deck.depth, profile=deck.profile or None, deck_id=deck.id)

    # --- 사용 ON/OFF · 삭제 ----------------------------------------------------------------

    def set_enabled(self, vault_id: str, deck_id: str, enabled: bool) -> KnowledgeDeck:
        deck = self._get(vault_id, deck_id)
        deck.is_checked = bool(enabled)
        deck.updated_at = int(time.time() * 1000)
        self._registry.upsert_deck(deck.project_id, deck)
        return deck

    def delete(self, vault_id: str, deck_id: str) -> bool:
        deck = self._get(vault_id, deck_id)
        if deck.job_id:
            self._jobs.cancel(deck.job_id)
        self._folders.remove(deck_id)
        return self._registry.delete_deck(deck.project_id, deck_id)
