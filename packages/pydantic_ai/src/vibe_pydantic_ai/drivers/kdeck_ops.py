"""Spec-Kit Feature 002 선택 서브모듈 드라이버: mcp-kdeck (knowledge.* 10종)."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

from ..contracts import SessionStateStore, ToolDualOutput


class KdeckDriver:
    """볼트 내 `.vibe/decks/*.json` 또는 `decks/*.json` 지식 덱 조회 드라이버."""

    def __init__(self, store: SessionStateStore, session_id: str) -> None:
        self.store = store
        self.session_id = session_id

    def _load_decks(self) -> dict[str, dict[str, Any]]:
        st = self.store.load(self.session_id)
        vr = st.get("vaultRoot")
        if not vr:
            return {}
        root = Path(vr)
        decks: dict[str, dict[str, Any]] = {}
        for sub in (root / ".vibe" / "decks", root / "decks"):
            if not sub.is_dir():
                continue
            for p in sorted(sub.glob("*.json")):
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    did = str(data.get("deckId") or p.stem)
                    decks[did] = data
                except Exception:
                    continue
        return decks

    def _pick(self, deck_id: Optional[str]) -> tuple[str, dict[str, Any]]:
        decks = self._load_decks()
        if not decks:
            raise ValueError("첨부된 지식 덱이 없습니다.")
        if deck_id and deck_id in decks:
            return deck_id, decks[deck_id]
        did = next(iter(decks))
        return did, decks[did]

    def synthesis(self, deckId: Optional[str] = None) -> ToolDualOutput:
        decks = self._load_decks()
        if not decks:
            return ToolDualOutput(for_llm="첨부된 지식 덱이 없습니다.", ok=False)
        targets = {deckId: decks[deckId]} if deckId and deckId in decks else decks
        lines = []
        for did, d in targets.items():
            syn = d.get("synthesis") or {}
            lines.append(f"[덱 종합: {did}] {syn.get('overview', '')}")
            if syn.get("crossAxes"):
                lines.append("  # 가로축: " + ", ".join(syn["crossAxes"]))
            if syn.get("conflicts"):
                lines.append("  # 결손·상충: " + "; ".join(syn["conflicts"]))
        return ToolDualOutput(for_llm="\n".join(lines))

    def toc(self, deckId: Optional[str] = None, sectionId: Optional[str] = None, maxLevel: int = 3) -> ToolDualOutput:
        did, d = self._pick(deckId)
        rows = [f"[덱 목차: {did}]"]
        for node in d.get("toc", []):
            if int(node.get("level", 1)) > maxLevel:
                continue
            if sectionId and node.get("sectionId") != sectionId:
                continue
            rows.append(f"- [{node.get('nodeId')}] L{node.get('level', 1)} {node.get('title')} (p.{node.get('pageRange', '?')})")
        return ToolDualOutput(for_llm="\n".join(rows))

    def lookup(self, query: str, deckId: Optional[str] = None) -> ToolDualOutput:
        did, d = self._pick(deckId)
        ql = query.lower()
        hits = [
            f"- [{c.get('cardId')}] {c.get('title', '')}: {c.get('summary', '')[:120]}"
            for c in d.get("cards", [])
            if ql in json.dumps(c, ensure_ascii=False).lower()
        ]
        return ToolDualOutput(for_llm=f"[knowledge.lookup '{query}' in {did}] {len(hits)}건\n" + "\n".join(hits[:12]))

    def grep(self, pattern: str, deckId: Optional[str] = None, regex: bool = False, sectionId: Optional[str] = None) -> ToolDualOutput:
        did, d = self._pick(deckId)
        rx = re.compile(pattern, re.I) if regex else re.compile(re.escape(pattern), re.I)
        hits = []
        for c in d.get("cards", []):
            if sectionId and c.get("sectionId") != sectionId:
                continue
            src = str(c.get("sourceText") or c.get("summary") or "")
            if rx.search(src):
                hits.append(f"- [{c.get('cardId')}] {src[:140]}")
        return ToolDualOutput(for_llm=f"[knowledge.grep '{pattern}' in {did}] {len(hits)}건\n" + "\n".join(hits[:15]))

    def section(self, sectionId: str, deckId: Optional[str] = None) -> ToolDualOutput:
        did, d = self._pick(deckId)
        cards = [c for c in d.get("cards", []) if c.get("sectionId") == sectionId]
        return ToolDualOutput(for_llm=f"[섹션 {sectionId} in {did}] 카드 {len(cards)}장\n" + "\n".join(f"- [{c['cardId']}] {c.get('summary', '')[:120]}" for c in cards))

    def cards(self, cardIds: list[str], deckId: Optional[str] = None) -> ToolDualOutput:
        did, d = self._pick(deckId)
        by_id = {c.get("cardId"): c for c in d.get("cards", [])}
        out = []
        for cid in cardIds[:6]:
            c = by_id.get(cid)
            if c:
                out.append(json.dumps(c, ensure_ascii=False))
        return ToolDualOutput(for_llm="\n".join(out) or f"카드를 찾을 수 없습니다: {cardIds}")

    def assets(self, deckId: Optional[str] = None, kind: Optional[str] = None, query: Optional[str] = None) -> ToolDualOutput:
        did, d = self._pick(deckId)
        hits = []
        for c in d.get("cards", []):
            for a in c.get("assets", []):
                if kind and a.get("kind") != kind:
                    continue
                if query and query.lower() not in json.dumps(a, ensure_ascii=False).lower():
                    continue
                hits.append(f"- [{c.get('cardId')}] ({a.get('kind')}) {a.get('caption', '')}")
        return ToolDualOutput(for_llm=f"[knowledge.assets in {did}] {len(hits)}건\n" + "\n".join(hits[:20]))

    def locate(self, page: int, deckId: Optional[str] = None, bbox: Optional[list[float]] = None, source: Optional[str] = None) -> ToolDualOutput:
        did, d = self._pick(deckId)
        blocks = [b for b in d.get("blocks", []) if int(b.get("page", -1)) == int(page)]
        return ToolDualOutput(
            for_llm=f"[knowledge.locate {did} p.{page}] {len(blocks)}블록\n" + "\n".join(json.dumps(b, ensure_ascii=False) for b in blocks[:15])
        )

    def filter_blocks(
        self,
        deckId: Optional[str] = None,
        nodeIds: Optional[list[str]] = None,
        sectionIds: Optional[list[str]] = None,
        roles: Optional[list[str]] = None,
        query: Optional[str] = None,
        limit: int = 60,
    ) -> ToolDualOutput:
        did, d = self._pick(deckId)
        res = []
        for b in d.get("blocks", []):
            if nodeIds and not any(str(b.get("nodeId", "")).startswith(nid) for nid in nodeIds):
                continue
            if sectionIds and b.get("sectionId") not in sectionIds:
                continue
            if roles and b.get("role") not in roles:
                continue
            if query and query.lower() not in str(b.get("text", "")).lower():
                continue
            res.append(b)
            if len(res) >= limit:
                break
        return ToolDualOutput(for_llm=json.dumps({"deckId": did, "vaultPath": d.get("vaultPath"), "blocks": res}, ensure_ascii=False))

    def source(self, cardId: str, deckId: Optional[str] = None, lineFrom: Optional[int] = None, lineTo: Optional[int] = None) -> ToolDualOutput:
        did, d = self._pick(deckId)
        card = next((c for c in d.get("cards", []) if c.get("cardId") == cardId), None)
        if not card:
            return ToolDualOutput(for_llm=f"카드 미발견: {cardId}", ok=False)
        vault_path = str(d.get("vaultPath") or f"decks/{did}.json")
        delta = self.store.record_read(self.session_id, vault_path, f"card:{cardId}")
        return ToolDualOutput(for_llm=f"[{did}:{cardId} 원문]\n{card.get('sourceText') or card.get('summary', '')}", read_paths_delta=delta)
