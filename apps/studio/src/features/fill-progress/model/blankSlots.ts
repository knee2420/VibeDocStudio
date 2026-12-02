import { getBlockSlotIds, slotFillState, type VDocDocument } from "@vibe/vdoc-schema";

/**
 * N2 넛지 (Make it Easy — 다음 할 일 하나만).
 * "문서를 완성하라" 대신 "이 칸 하나만 채워"를 건네기 위해, 문서의 빈 칸을 읽는 순서대로 세운다.
 * (사이드바 레퍼런스 #33 GOV.UK 할 일 목록 · #34·35 PandaDoc 남은 개수 + Next 버튼 · #37 Workflowy 끝낸 줄 흐리게)
 */
export interface BlankSlotRef {
  pageId: string;
  slotId: string;
  label: string;
}

/** 쪽 → 블록 순서대로, 잠기지 않았고 비어 있는 칸 (승인 대기 제안이 있는 칸은 제외). */
export function listBlankSlots(doc: VDocDocument | null | undefined, stagedIds?: ReadonlySet<string>): BlankSlotRef[] {
  if (!doc) return [];
  const out: BlankSlotRef[] = [];
  const seen = new Set<string>();
  for (const page of doc.pages) {
    for (const block of page.blocks) {
      for (const slotId of getBlockSlotIds(block)) {
        if (seen.has(slotId)) continue;
        seen.add(slotId);
        const slot = doc.slots[slotId];
        if (!slot) continue;
        if (slotFillState(slot, stagedIds) === "empty") out.push({ pageId: page.pageId, slotId, label: slot.label });
      }
    }
  }
  return out;
}

/** 채울 대상(잠기지 않은) 칸이 하나라도 있는가 — 블록이 없는 빈 문서에서 "빈칸 없음"이라고 오해시키지 않게. */
export function countFillableSlots(doc: VDocDocument | null | undefined): number {
  if (!doc) return 0;
  const ids = new Set<string>();
  for (const page of doc.pages) for (const block of page.blocks) for (const id of getBlockSlotIds(block)) ids.add(id);
  let n = 0;
  for (const id of ids) {
    const slot = doc.slots[id];
    if (slot && slotFillState(slot) !== "locked") n++;
  }
  return n;
}

/** 쪽마다 빈 칸 수 (사이드바 진행 표시). */
export function blankCountByPage(blanks: BlankSlotRef[]): Map<string, number> {
  const m = new Map<string, number>();
  for (const b of blanks) m.set(b.pageId, (m.get(b.pageId) ?? 0) + 1);
  return m;
}

/** 지금 고른 칸 다음의 빈 칸 (끝이면 처음으로). */
export function nextBlankAfter(blanks: BlankSlotRef[], currentSlotId: string | null): BlankSlotRef | null {
  if (blanks.length === 0) return null;
  if (!currentSlotId) return blanks[0];
  const idx = blanks.findIndex((b) => b.slotId === currentSlotId);
  return blanks[(idx + 1) % blanks.length] ?? blanks[0];
}
