import React, { useState } from "react";
import { Brain, RefreshCw } from "lucide-react";
import { useStore } from "zustand";

import { decksForSource, deckSummary, type V2AiWorkspace } from "@vibe/ai-vault";

const STAGE_LABELS: Record<string, string> = {
  queued: "대기 중",
  ingest: "수집·계층 컴파일",
  segment: "조각 분할",
  enrich: "LLM 심층 보강",
  assemble: "덱 조립",
  synthesize: "전체 종합·교차 링크",
  quality: "품질·좌표 검증",
  write: "산출물 저장",
  done: "완료",
};

/**
 * 원본 뷰어(PDF) 툴바 — 이 자료에 연결된 지식 덱 · 사용 ON/OFF · 색인 깊이(구조/심층).
 *   덱 없음: "지식 덱 만들기" (구조 빠른 색인 / 심층 LLM 선택)
 *   색인 중: 진행률 + 단계 라벨
 *   있음: 덱 이름 + ON/OFF 스위치 (팝오버: 덱 폴더 · 카드 수 · 깊이별 재색인)
 */
export const DeckSourceBadge: React.FC<{ readonly ai: V2AiWorkspace; readonly path: string }> = ({ ai, path }) => {
  const decks = useStore(ai.decks.store, (s) => s.decks);
  const [open, setOpen] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const deck = decksForSource(decks, path)[0] ?? null;

  if (!deck) {
    return (
      <div className="relative mr-1 flex items-center">
        <button
          type="button"
          data-testid="pdf-deck-create"
          onClick={() => setCreateOpen((v) => !v)}
          className="flex items-center gap-1 rounded border border-white/10 px-2 py-0.5 text-[10.5px] text-slate-400 hover:border-violet-400/50 hover:text-violet-200"
          title="이 자료를 지식 덱으로 만든다 — 같은 폴더에 .kdeck 폴더가 생긴다"
        >
          <Brain className="h-3 w-3" />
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
  const stageLabel = deck.stage ? STAGE_LABELS[deck.stage] ?? deck.stage : "";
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
        {indexing && (
          <span className="text-amber-300">
            {deck.progress ?? 0}%{stageLabel ? ` · ${stageLabel}` : ""}
          </span>
        )}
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
          <div className="mb-1 flex items-center justify-between">
            <span className="font-semibold text-slate-100">{deck.title}</span>
            <span className="rounded bg-white/5 px-1.5 py-0.5 text-[9.5px] text-slate-400">
              {deck.depth === "enriched" ? "심층 LLM" : "구조"}
            </span>
          </div>
          <div className="truncate text-slate-500" title={deck.vaultDir}>
            {deck.vaultDir}
          </div>
          <div className="mt-1">
            {indexing ? `색인 중 ${deck.progress ?? 0}% · ${stageLabel}` : deckSummary(deck)}
          </div>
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
