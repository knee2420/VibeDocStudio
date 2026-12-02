import { getBlockSlotIds, type StagedAiChange, type VDocDocument } from "@vibe/vdoc-schema";

/**
 * N3 넛지 (매핑 이해시키기) — "이 제안을 반영하면 무엇이 바뀌나"를 한 줄로.
 * 타이어 4등급처럼 결과를 숫자로만 던지지 않고, 반영 전에 영향 범위(칸 수 · 쪽 수)를 보여 준다.
 */
export interface ChangeImpact {
  slots: number;
  pages: number;
  outline: number;
  other: number;
}

export function computeImpact(changes: StagedAiChange[], docs: VDocDocument[], activeDocId: string | null): ChangeImpact {
  const slotIds = new Set<string>();
  const pageKeys = new Set<string>();
  let outline = 0;
  let other = 0;
  for (const c of changes) {
    if (c.targetKind === "slot-html") {
      slotIds.add(c.payload.slotId);
      const doc = docs.find((d) => d.docId === (c.docId ?? activeDocId));
      const page = doc?.pages.find((p) => p.blocks.some((b) => getBlockSlotIds(b).includes(c.payload.slotId)));
      if (doc && page) pageKeys.add(`${doc.docId}:${page.pageId}`);
    } else if (c.targetKind === "outline-node") {
      outline += 1;
    } else {
      other += 1;
    }
  }
  return { slots: slotIds.size, pages: pageKeys.size, outline, other };
}

/** "칸 3개 · 2쪽" 같은 사람 말. 바뀌는 게 없으면 빈 문자열. */
export function describeImpact(impact: ChangeImpact): string {
  const parts: string[] = [];
  if (impact.slots) parts.push(`칸 ${impact.slots}개`);
  if (impact.pages) parts.push(`${impact.pages}쪽`);
  if (impact.outline) parts.push(`목차 ${impact.outline}개`);
  if (impact.other) parts.push(`서식·속성 ${impact.other}개`);
  return parts.join(" · ");
}

/**
 * N4 넛지 (스마트 공개) — 근거를 눌러야 보이게 두지 않고 기본으로 노출.
 * 근거가 없으면 "근거 없음"으로 주황 표시해 검토를 유도한다.
 */
export function evidenceCount(change: StagedAiChange): number {
  return change.evidence?.length ?? 0;
}
