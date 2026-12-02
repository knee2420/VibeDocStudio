import { evidenceForSlot, getBlockSlotIds, slotFillState, type StagedAiChange, type VDocDocument } from "@vibe/vdoc-schema";

/**
 * N5 넛지 (능동적 선택 + 오류 예상) — 내보내기 직전 점검.
 *
 * 책의 경고 두 가지를 같이 지킨다.
 * - "선택 요구"는 단순한 예/아니오에 맞는다 → 항목마다 체크 하나.
 * - 피드백을 남발하면 아무도 안 읽고 다 누른다 → 항목은 딱 세 종류, 해당 없으면 아예 안 보인다.
 */
export type ExportCheckKind = "must-review" | "staged" | "ai-no-evidence";

export interface ExportCheckItem {
  kind: ExportCheckKind;
  title: string;
  detail: string;
  count: number;
  /** "보러 가기" 로 데려갈 첫 칸 */
  firstSlotId?: string;
  firstPageId?: string;
}

function pageOfSlot(doc: VDocDocument, slotId: string): string | undefined {
  return doc.pages.find((p) => p.blocks.some((b) => getBlockSlotIds(b).includes(slotId)))?.pageId;
}

export function buildExportChecks(doc: VDocDocument, queue: StagedAiChange[]): ExportCheckItem[] {
  const items: ExportCheckItem[] = [];
  const slots = Object.values(doc.slots);

  // 1) 템플릿이 "필수 확인"으로 지정했는데 아직 사람이 확인 표시를 안 한 칸
  const must = slots.filter((s) => s.constraints?.mustReview && !s.fill?.verifiedAt);
  if (must.length) {
    items.push({
      kind: "must-review",
      title: `필수 확인 칸 ${must.length}개`,
      detail: must.slice(0, 3).map((s) => s.label).join(" · ") + (must.length > 3 ? " …" : ""),
      count: must.length,
      firstSlotId: must[0].slotId,
      firstPageId: pageOfSlot(doc, must[0].slotId),
    });
  }

  // 2) 아직 반영 · 거절하지 않은 AI 제안 (내보내면 빠진다)
  const staged = queue.filter((c) => !c.docId || c.docId === doc.docId);
  if (staged.length) {
    items.push({
      kind: "staged",
      title: `검토 안 한 AI 제안 ${staged.length}건`,
      detail: "반영하지 않은 제안은 내보내는 파일에 들어가지 않아요",
      count: staged.length,
    });
  }

  // 3) AI 가 근거 없이 쓰고 아직 아무도 확인하지 않은 칸
  const noEvidence = slots.filter(
    (s) => slotFillState(s) === "ai-draft" && evidenceForSlot(doc, s.slotId).filter((l) => l.status !== "missing").length === 0,
  );
  if (noEvidence.length) {
    items.push({
      kind: "ai-no-evidence",
      title: `근거 없이 AI 가 쓴 칸 ${noEvidence.length}개`,
      detail: "사실 · 수치가 맞는지 한 번 더 확인해 주세요",
      count: noEvidence.length,
      firstSlotId: noEvidence[0].slotId,
      firstPageId: pageOfSlot(doc, noEvidence[0].slotId),
    });
  }
  return items;
}
