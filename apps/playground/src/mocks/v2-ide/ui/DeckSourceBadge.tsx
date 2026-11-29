import React, { useState } from "react";
import { Brain, RefreshCw } from "lucide-react";
import { useStore } from "zustand";

import { decksForSource, deckSummary, type V2AiWorkspace } from "@vibe/ai-vault";

/**
 * 원본 뷰어(PDF) 툴바 — 이 자료에 연결된 지식 덱 · 사용 ON/OFF.
 *   덱 없음: "지식 덱 만들기"
 *   색인 중: 진행률
 *   있음: 덱 이름 + ON/OFF 스위치 (팝오버: 덱 폴더 · 카드 수 · 원본 바뀜 → 다시 색인)
 */
export const DeckSourceBadge: React.FC<{ readonly ai: V2AiWorkspace; readonly path: string }> = ({ ai, path }) => {
  const decks = useStore(ai.decks.store, (s) => s.decks);
  const [open, setOpen] = useState(false);
  const deck = decksForSource(decks, path)[0] ?? null;

  if (!deck) {
    return (
      <button
        type="button"
        data-testid="pdf-deck-create"
        onClick={() => void ai.decks.promote([path])}
        className="mr-1 flex items-center gap-1 rounded border border-white/10 px-2 py-0.5 text-[10.5px] text-slate-400 hover:border-violet-400/50 hover:text-violet-200"
        title="이 자료를 지식 덱으로 만든다 — 같은 폴더에 .kdeck 폴더가 생긴다"
      >
        <Brain className="h-3 w-3" />
        <span>지식 덱 만들기</span>
      </button>
    );
  }

  const indexing = deck.status === "queued" || deck.status === "indexing";
  return (
    <div className="relative mr-1 flex items-center" data-testid="pdf-deck-badge">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className={`flex items-center gap-1 rounded-l border px-2 py-0.5 text-[10.5px] ${
          deck.isChecked ? "border-violet-400/50 bg-violet-500/15 text-violet-200" : "border-white/10 text-slate-400"
        }`}
        title={`${deck.vaultDir}\n${deckSummary(deck)}`}
      >
        <Brain className="h-3 w-3" />
        <span className="max-w-[120px] truncate">지식 덱</span>
        {indexing && <span className="text-amber-300">{deck.progress ?? 0}%</span>}
        {!indexing && deck.stale && <span className="text-amber-300">원본 바뀜</span>}
      </button>
      <button
        type="button"
        data-testid="pdf-deck-toggle"
        role="switch"
        aria-checked={deck.isChecked}
        onClick={() => void ai.decks.setEnabled(deck.id, !deck.isChecked)}
        className={`rounded-r border border-l-0 px-1.5 py-0.5 text-[10px] font-bold ${
          deck.isChecked ? "border-violet-400/50 bg-violet-500 text-white" : "border-white/10 bg-transparent text-slate-500"
        }`}
        title={deck.isChecked ? "사용 중 — 누르면 끈다 (지식 덱 분석 스킬이 이 덱을 쓰지 않는다)" : "꺼짐 — 누르면 켠다"}
      >
        {deck.isChecked ? "ON" : "OFF"}
      </button>
      {open && (
        <div className="absolute right-0 top-full z-50 mt-1 w-64 rounded-md border border-white/10 bg-[#1f2023] p-2 text-[11px] text-slate-300 shadow-xl">
          <div className="mb-1 font-semibold text-slate-100">{deck.title}</div>
          <div className="truncate text-slate-500" title={deck.vaultDir}>
            {deck.vaultDir}
          </div>
          <div className="mt-1">{indexing ? `색인 중 ${deck.progress ?? 0}% · ${deck.stage ?? ""}` : deckSummary(deck)}</div>
          {deck.stale && <div className="mt-1 text-amber-300">원본이 색인 뒤에 바뀌었습니다.</div>}
          <div className="mt-1.5 text-[10.5px] leading-4 text-slate-500">
            Composer 에서 <b className="text-violet-300">/지식덱</b> 으로 스킬을 켜면 이 덱(ON 일 때)을 근거로 답한다.
          </div>
          {!indexing && (
            <button
              type="button"
              onClick={() => {
                void ai.decks.reindex(deck.id);
                setOpen(false);
              }}
              className="mt-1.5 flex items-center gap-1 rounded border border-white/10 px-2 py-0.5 hover:border-violet-400/50 hover:text-violet-200"
            >
              <RefreshCw className="h-3 w-3" /> 다시 색인
            </button>
          )}
        </div>
      )}
    </div>
  );
};
