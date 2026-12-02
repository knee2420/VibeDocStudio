import React from "react";
import { ArrowRight, PartyPopper } from "lucide-react";

import { useBlankSlots } from "../model/useBlankSlots";

/**
 * N2 넛지 — 캔버스 오른쪽 위에 떠 있는 "다음 빈칸 →" 알약.
 * 줄을 하나 더 늘리지 않으려고(S4) 막대가 아니라 떠 있는 작은 알약으로 둔다.
 * 다 채우면 "빈칸 없음"으로 바뀌어 끝냈다는 피드백을 준다.
 */
export const NextBlankPill: React.FC = () => {
  const { blanks, fillable, goNext } = useBlankSlots();
  const done = blanks.length === 0;
  if (fillable === 0) return null; // 채울 칸이 아직 없는 빈 문서

  return (
    <div className="pointer-events-none absolute right-24 top-2 z-20">
      <button
        type="button"
        data-testid="next-blank-pill"
        disabled={done}
        onClick={goNext}
        title={done ? "채울 칸을 모두 채웠어요" : "다음으로 비어 있는 칸으로 이동해요"}
        className={`pointer-events-auto h-7 pl-2.5 pr-2 rounded-full border text-[11.5px] font-medium whitespace-nowrap inline-flex items-center gap-1.5 shadow-[0_4px_14px_rgba(0,0,0,0.08)] transition ${
          done
            ? "bg-emerald-50 border-emerald-200 text-emerald-700 cursor-default"
            : "bg-white border-[#e6e6e8] text-[#18181b] hover:bg-[#f7f7f8] cursor-pointer"
        }`}
      >
        {done ? (
          <>
            <PartyPopper className="w-3.5 h-3.5" /> 빈칸 없음
          </>
        ) : (
          <>
            <span className="text-[#6e6e73]">빈칸 {blanks.length}개</span>
            <span className="w-px h-3 bg-[#e6e6e8]" />
            다음 빈칸
            <ArrowRight className="w-3.5 h-3.5" />
          </>
        )}
      </button>
    </div>
  );
};
