import React, { useState } from "react";
import { Brain, Loader2, RefreshCw, Square } from "lucide-react";
import { useStore } from "zustand";

import { decksForSource, deckSummary, formatDeckStage, type V2AiWorkspace } from "@vibe/ai-vault";

/**
 * 원본 뷰어(PDF) 툴바 — 이 자료에 연결된 지식 덱 · 사용 ON/OFF · 색인 깊이(구조/심층).
 *   덱 없음: "지식 덱 만들기" (구조 빠른 색인 / 심층 LLM 선택)
 *   색인 중: 한 줄 고정 배지(스피너 + %) · 팝오버에서 단계/배치/카드/중지 제어
 *   있음: 덱 이름 + ON/OFF 스위치 (팝오버: 덱 폴더 · 카드 수 · 깊이별 재색인)
 */
export const DeckSourceBadge: React.FC<{ readonly ai: V2AiWorkspace; readonly path: string }> = ({ ai, path }) => {
  const decks = useStore(ai.decks.store, (s) => s.decks);
  const [open, setOpen] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const deck = decksForSource(decks, path)[0] ?? null;

  if (!deck) {
    return (
      <div className="relative mr-1 flex shrink-0 items-center">
        <button
          type="button"
          data-testid="pdf-deck-create"
          onClick={() => setCreateOpen((v) => !v)}
          className="flex items-center gap-1 whitespace-nowrap rounded border border-white/10 px-2 py-0.5 text-[10.5px] text-slate-400 hover:border-violet-400/50 hover:text-violet-200"
          title="이 자료를 지식 덱으로 만든다 — 같은 폴더에 .kdeck 폴더가 생긴다"
        >
          <Brain className="h-3 w-3 shrink-0" />
          <span>지식 덱 만들기</span>
        </button>
        {createOpen && (
          <div className="absolute right-0 top-full z-50 mt-1 w-60 rounded-md border border-white/10 bg-[#1f2023] p-2 text-[11px] text-slate-300 shadow-xl">
            <div className="mb-1.5 font-semibold text-slate-100">색인 깊이 선택</div>
            <button
              type="button"
              data-testid="pdf-deck-create-structural"
              onClick={() => {
                setCreateOpen(false);
                void ai.decks.promote([path], { depth: "structural" });
              }}
              className="mb-1 w-full rounded border border-white/10 px-2 py-1 text-left hover:border-violet-400/50 hover:bg-violet-500/10"
            >
              <div className="font-semibold text-slate-100">⚡ 빠른 구조 색인 (기본)</div>
              <div className="text-[10px] text-slate-400">표준 계층 · 공간 bbox · 표/그림 · 가로축 (수 초)</div>
            </button>
            <button
              type="button"
              data-testid="pdf-deck-create-enriched"
              onClick={() => {
                setCreateOpen(false);
                void ai.decks.promote([path], { depth: "enriched" });
              }}
              className="w-full rounded border border-white/10 px-2 py-1 text-left hover:border-violet-400/50 hover:bg-violet-500/10"
            >
              <div className="font-semibold text-violet-200">🧠 심층 LLM 색인</div>
              <div className="text-[10px] text-slate-400">고밀도 카드 요약 · 멀티모달 그림 해석 · 전체 종합</div>
            </button>
          </div>
        )}
      </div>
    );
  }

  const indexing = deck.status === "queued" || deck.status === "indexing";
  const stageText = formatDeckStage(deck.stage, deck.stageDetail);
  const pct = Math.max(0, Math.min(100, Math.round(deck.progress ?? 0)));
  return (
    <div className="relative mr-1 flex shrink-0 items-center whitespace-nowrap" data-testid="pdf-deck-badge">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className={`flex items-center gap-1 whitespace-nowrap rounded-l border px-2 py-0.5 text-[10.5px] ${
          deck.isChecked ? "border-violet-400/50 bg-violet-500/15 text-violet-200" : "border-white/10 text-slate-400"
        }`}
        title={indexing ? `${deck.vaultDir}\n${pct}% · ${stageText}` : `${deck.vaultDir}\n${deckSummary(deck)}`}
      >
        {indexing ? (
          <Loader2 className="h-3 w-3 shrink-0 animate-spin text-amber-300" />
        ) : (
          <Brain className="h-3 w-3 shrink-0" />
        )}
        <span>지식 덱</span>
        {indexing && <span className="font-semibold tabular-nums text-amber-300">{pct}%</span>}
        {!indexing && deck.stale && <span className="text-amber-300">원본 바뀜</span>}
      </button>
      <button
        type="button"
        data-testid="pdf-deck-toggle"
        role="switch"
        aria-checked={deck.isChecked}
        onClick={() => void ai.decks.setEnabled(deck.id, !deck.isChecked)}
        className={`whitespace-nowrap rounded-r border border-l-0 px-1.5 py-0.5 text-[10px] font-bold ${
          deck.isChecked ? "border-violet-400/50 bg-violet-500 text-white" : "border-white/10 bg-transparent text-slate-500"
        }`}
        title={deck.isChecked ? "사용 중 — 누르면 끈다 (지식 덱 분석 스킬이 이 덱을 쓰지 않는다)" : "꺼짐 — 누르면 켠다"}
      >
        {deck.isChecked ? "ON" : "OFF"}
      </button>
      {open && (
        <div className="absolute right-0 top-full z-50 mt-1 w-72 whitespace-normal rounded-md border border-white/10 bg-[#1f2023] p-2.5 text-[11px] text-slate-300 shadow-xl">
          <div className="mb-1 flex items-center justify-between gap-2">
            <span className="truncate font-semibold text-slate-100">{deck.title}</span>
            <span className="shrink-0 rounded bg-white/5 px-1.5 py-0.5 text-[9.5px] text-slate-400">
              {deck.depth === "enriched" ? "심층 LLM" : "구조"}
            </span>
          </div>
          <div className="truncate text-slate-500" title={deck.vaultDir}>
            {deck.vaultDir}
          </div>
          {indexing ? (
            <div className="mt-2">
              <div className="flex items-center justify-between text-[10.5px] text-amber-200">
                <span className="truncate">{stageText}</span>
                <span className="ml-2 shrink-0 font-semibold tabular-nums">{pct}%</span>
              </div>
              <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-white/10">
                <div
                  className="h-full rounded-full bg-amber-400 transition-all duration-300"
                  style={{ width: `${Math.max(pct, 3)}%` }}
                />
              </div>
              {deck.jobId && (
                <div className="mt-2 flex justify-end">
                  <button
                    type="button"
                    data-testid="pdf-deck-cancel"
                    onClick={() => {
                      void ai.decks.cancel(deck.id);
                      setOpen(false);
                    }}
                    className="flex items-center gap-1 rounded border border-rose-400/40 bg-rose-500/10 px-2 py-0.5 text-[10.5px] text-rose-200 hover:bg-rose-500/20"
                  >
                    <Square className="h-2.5 w-2.5" /> 색인 중지
                  </button>
                </div>
              )}
            </div>
          ) : (
            <div className="mt-1">{deckSummary(deck)}</div>
          )}
          {deck.stale && <div className="mt-1 text-amber-300">원본이 색인 뒤에 바뀌었습니다.</div>}
          <div className="mt-1.5 text-[10.5px] leading-4 text-slate-500">
            Composer 에서 <b className="text-violet-300">/지식덱</b> 으로 스킬을 켜면 이 덱(ON 일 때)을 근거로 답한다.
          </div>
          {!indexing && (
            <div className="mt-1.5 flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => {
                  void ai.decks.reindex(deck.id, { depth: "structural" });
                  setOpen(false);
                }}
                className="flex items-center gap-1 rounded border border-white/10 px-2 py-0.5 hover:border-violet-400/50 hover:text-violet-200"
              >
                <RefreshCw className="h-3 w-3" /> 구조 재색인
              </button>
              <button
                type="button"
                onClick={() => {
                  void ai.decks.reindex(deck.id, { depth: "enriched" });
                  setOpen(false);
                }}
                className="flex items-center gap-1 rounded border border-violet-400/30 bg-violet-500/10 px-2 py-0.5 text-violet-200 hover:border-violet-400/60"
              >
                <Brain className="h-3 w-3" /> 심층(LLM)
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
