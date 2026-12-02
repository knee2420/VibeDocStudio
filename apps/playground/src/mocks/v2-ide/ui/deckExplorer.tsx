import React from "react";
import { Brain, RefreshCw, Power } from "lucide-react";

import { deckOfFolder, decksForSource, isKdeckPath, type V2AiWorkspace, type VaultDeckView } from "@vibe/ai-vault";
import type { ExplorerCustomContextAction, FileExplorerPresentationOverride } from "@vibe/file-explorer/ui";

/**
 * 탐색기 ↔ 볼트 지식 덱 (화면 조립만 — 규칙은 `@vibe/ai-vault` knowledgeDecks).
 *   원본 파일: 연결된 덱이 있으면 배지 (ON · OFF · 색인 중 · 원본 바뀜)
 *   덱 폴더(`*.kdeck`): 뇌 아이콘 + 상태 배지
 *   우클릭: 지식 덱 만들기 · 사용 켜기/끄기 · 다시 색인
 */

const SOURCE_EXT = /\.(pdf|md|markdown|txt|html?|docx|hwpx|hwp|pptx|xlsx|csv|json)$/i;

function deckBadge(deck: VaultDeckView): { badge: string; tone: string } {
  if (deck.status === "queued" || deck.status === "indexing") {
    return { badge: `색인 ${Math.max(0, Math.min(99, deck.progress ?? 0))}%`, tone: "bg-amber-500/20 text-amber-300" };
  }
  if (deck.status === "failed" && !deck.usable) return { badge: "덱 실패", tone: "bg-rose-500/20 text-rose-300" };
  if (deck.missingSource) return { badge: "원본 없음", tone: "bg-rose-500/20 text-rose-300" };
  if (deck.stale) return { badge: "덱 · 원본 바뀜", tone: "bg-amber-500/20 text-amber-300" };
  return deck.isChecked
    ? { badge: "덱 ON", tone: "bg-violet-500/25 text-violet-200" }
    : { badge: "덱 OFF", tone: "bg-slate-500/20 text-slate-400" };
}

export function deckFilePresentation(decks: readonly VaultDeckView[], path: string): FileExplorerPresentationOverride | null {
  const linked = decksForSource(decks, path).filter((d) => d.sourceVaultPaths.includes(path));
  if (!linked.length) return null;
  const { badge, tone } = deckBadge(linked[0]);
  return { badge: linked.length > 1 ? `${badge} +${linked.length - 1}` : badge, badgeToneClass: tone };
}

export function deckFolderPresentation(decks: readonly VaultDeckView[], path: string): FileExplorerPresentationOverride | null {
  if (!path.toLowerCase().endsWith(".kdeck")) return null;
  const deck = deckOfFolder(decks, path);
  const { badge, tone } = deck ? deckBadge(deck) : { badge: "KDECK", tone: "bg-violet-500/15 text-violet-300" };
  return {
    icon: <Brain className={`h-3.5 w-3.5 ${deck?.isChecked === false ? "text-slate-500" : "text-violet-400"}`} />,
    badge,
    badgeToneClass: tone,
  };
}

export function deckContextActions(ai: V2AiWorkspace): ExplorerCustomContextAction[] {
  const decksOf = (path: string): VaultDeckView[] => {
    const all = ai.decks.store.getState().decks;
    const own = deckOfFolder(all, path);
    return own ? [own] : decksForSource(all, path).filter((d) => d.sourceVaultPaths.includes(path));
  };
  return [
    {
      id: "kdeck-promote",
      label: "지식 덱 만들기 (.kdeck)",
      icon: <Brain className="h-3.5 w-3.5 text-violet-400" />,
      targetKinds: ["file", "folder"],
      when: (path, kind) => !isKdeckPath(path) && (kind === "folder" || SOURCE_EXT.test(path)) && decksOf(path).length === 0,
      onSelect: (path) => {
        void ai.decks.promote([path]);
      },
    },
    {
      id: "kdeck-toggle",
      label: "지식 덱 사용 켜기 / 끄기",
      icon: <Power className="h-3.5 w-3.5 text-violet-400" />,
      targetKinds: ["file", "folder"],
      when: (path) => decksOf(path).length > 0,
      onSelect: (path) => {
        const deck = decksOf(path)[0];
        if (deck) void ai.decks.setEnabled(deck.id, !deck.isChecked);
      },
    },
    {
      id: "kdeck-reindex",
      label: "지식 덱 다시 색인",
      icon: <RefreshCw className="h-3.5 w-3.5 text-violet-400" />,
      targetKinds: ["file", "folder"],
      when: (path) => decksOf(path).some((d) => d.status !== "queued" && d.status !== "indexing" && !d.missingSource),
      onSelect: (path) => {
        const deck = decksOf(path)[0];
        if (deck) void ai.decks.reindex(deck.id);
      },
    },
  ];
}
