import React from "react";
import { Brain, X } from "lucide-react";
import { useStore } from "zustand";

import { pickSkillDecks, type V2AiWorkspace } from "@vibe/ai-vault";

/**
 * Composer 칩 줄 위 — 지식 덱 스킬.
 *   꺼짐: 지금 보는 자료에 쓸 수 있는 덱이 있으면 "켜기" 안내만 (덱은 첨부되지 않는다)
 *   켜짐: 이번 메시지에 붙을 덱 칩 (× 로 이번 대화에서만 빼기) · 끄기
 * 스킬은 사용자가 이 버튼이나 `/지식덱` 으로 켤 때만 작동한다.
 */
export const DeckSkillStrip: React.FC<{ readonly ai: V2AiWorkspace; readonly revision: number }> = ({ ai }) => {
  const s = useStore(ai.decks.store);
  const focus = ai.deckFocusPaths();
  const all = pickSkillDecks(s.decks, focus, []);
  const picked = pickSkillDecks(s.decks, focus, s.skillExcluded);
  if (!s.skillOn && all.decks.length === 0) return null;

  if (!s.skillOn) {
    return (
      <div data-testid="v2-deck-skill-strip" className="mb-1 flex items-center gap-1.5">
        <button
          type="button"
          data-testid="v2-deck-skill-toggle"
          onClick={() => ai.decks.setSkill(true)}
          className="flex items-center gap-1 rounded-md border border-dashed border-violet-300 bg-white px-2 py-0.5 text-[11px] text-violet-700 hover:bg-violet-50"
          title="켜면 이 대화의 메시지마다 지식 덱(목차 · 카드 · 표 · 교차 링크)을 근거로 붙인다 — /지식덱 으로도 켤 수 있다"
        >
          <Brain className="h-3 w-3" />
          지식 덱 분석 켜기
          <span className="text-violet-400">· {all.matched ? "보는 자료의 덱" : "사용 중 덱"} {all.decks.length}</span>
        </button>
      </div>
    );
  }

  return (
    <div data-testid="v2-deck-skill-strip" className="mb-1 flex flex-wrap items-center gap-1 rounded-md border border-violet-300 bg-violet-50 px-1.5 py-1">
      <span className="flex items-center gap-1 text-[11px] font-semibold text-violet-800">
        <Brain className="h-3 w-3" />
        지식 덱 분석
      </span>
      {picked.decks.length === 0 && (
        <span className="text-[11px] text-violet-500">
          {s.decks.some((d) => d.usable && !d.isChecked)
            ? "켜진 덱이 없습니다 — 원본 뷰어 툴바에서 지식 덱을 ON"
            : s.decks.some((d) => d.status === "queued" || d.status === "indexing")
              ? "덱을 색인하는 중입니다"
              : "쓸 수 있는 덱이 없습니다 — 자료를 우클릭해 \"지식 덱 만들기\""}
        </span>
      )}
      {picked.decks.map((d) => (
        <span
          key={d.id}
          data-testid="v2-deck-skill-chip"
          className="flex max-w-[180px] items-center gap-1 rounded border border-violet-200 bg-white px-1.5 py-0.5 text-[10.5px] text-violet-800"
          title={`${d.vaultDir}\n원본: ${d.sourceVaultPaths.join(", ")}`}
        >
          <span className="truncate">{d.title}</span>
          <button type="button" aria-label={`${d.title} 빼기`} onClick={() => ai.decks.exclude(d.id)} className="text-violet-400 hover:text-violet-800">
            <X className="h-2.5 w-2.5" />
          </button>
        </span>
      ))}
      {s.skillExcluded.length > 0 && (
        <button type="button" onClick={() => s.skillExcluded.forEach((id) => ai.decks.exclude(id, false))} className="text-[10.5px] text-violet-500 hover:text-violet-800">
          뺀 덱 되돌리기
        </button>
      )}
      <button
        type="button"
        data-testid="v2-deck-skill-off"
        onClick={() => ai.decks.setSkill(false)}
        className="ml-auto rounded px-1.5 py-0.5 text-[10.5px] text-violet-600 hover:bg-violet-100"
      >
        끄기
      </button>
    </div>
  );
};
