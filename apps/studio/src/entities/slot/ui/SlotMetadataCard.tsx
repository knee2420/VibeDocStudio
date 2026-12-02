import React from "react";
import { Lock, ShieldAlert, Sparkles, Unlock } from "lucide-react";

import type { VDocSlot } from "@vibe/vdoc-schema";

export interface SlotMetadataCardProps {
  slot: VDocSlot;
  onToggleLock: (slotId: string) => void;
  onToggleComposer: (slotId: string) => void;
  /** N5: 내보내기 전 필수 확인 칸 지정 전환 (없으면 버튼을 보이지 않는다). */
  onToggleMustReview?: (slotId: string) => void;
}

/**
 * 인스펙터 맨 위 (피그마 디자인 패널의 선택 머리): 슬롯 이름 · 역할 · id, 잠금 전환, 인라인 AI 열기.
 * 기능은 그대로다 — 잠금 전환(`onToggleLock`)과 슬롯 인라인 AI 열기(`onToggleComposer`).
 */
export const SlotMetadataCard: React.FC<SlotMetadataCardProps> = ({ slot, onToggleLock, onToggleComposer, onToggleMustReview }) => {
  const locked = Boolean(slot.constraints?.locked);
  const mustReview = Boolean(slot.constraints?.mustReview);
  return (
    <div className="fig-dsec">
      <div className="fig-dsec-head !h-10">
        <span className="min-w-0 truncate text-[13px]" title={slot.label}>
          {slot.label}
        </span>
        <div className="fig-dsec-actions">
          <button
            type="button"
            data-testid="slot-lock-toggle-btn"
            aria-pressed={locked}
            onClick={() => onToggleLock(slot.slotId)}
            title={locked ? "고정 틀 잠금됨 — 클릭하면 편집 가능 (자유 칸)" : "자유 칸 (편집 가능) — 클릭하면 고정 틀로 잠금"}
            className="fig-icon-btn"
          >
            {locked ? <Lock className="w-3.5 h-3.5" /> : <Unlock className="w-3.5 h-3.5" />}
          </button>
          {onToggleMustReview && (
            <button
              type="button"
              data-testid="slot-must-review-toggle-btn"
              aria-pressed={mustReview}
              onClick={() => onToggleMustReview(slot.slotId)}
              title={mustReview ? "필수 확인 칸 — 내보내기 전에 직접 확인해야 해요 (누르면 해제)" : "내보내기 전에 꼭 확인할 칸으로 지정"}
              className={`fig-icon-btn ${mustReview ? "!text-rose-600" : ""}`}
            >
              <ShieldAlert className="w-3.5 h-3.5" />
            </button>
          )}
          <button
            type="button"
            data-testid="slot-open-inline-ai-btn"
            onClick={() => onToggleComposer(slot.slotId)}
            title="이 칸에 인라인 AI 열기 (Ctrl+K)"
            className="fig-btn"
          >
            <Sparkles className="w-3 h-3 text-[var(--vds-accent)]" />
            프롬프트로 편집
          </button>
        </div>
      </div>
      <div className="flex items-center gap-1.5 min-w-0">
        <span className="fig-badge !ml-0">{slot.role}</span>
        {mustReview && <span className="fig-badge !ml-0 !bg-rose-50 !text-rose-700">필수 확인</span>}
        <span className={`fig-badge !ml-0 ${locked ? "!bg-[#fff1e5] !text-[#b54708]" : ""}`}>{locked ? "고정 틀 잠금됨" : "자유 칸 · 편집 가능"}</span>
        <code className="fig-mono text-black/40 truncate ml-auto" title={slot.slotId}>
          {slot.slotId}
        </code>
      </div>
    </div>
  );
};
