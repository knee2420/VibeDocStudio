import { useMemo } from "react";

import { stagedSlotIds, useAiStagingStore } from "@/entities/ai-staging";
import { useSlotSelectionStore } from "@/entities/slot";
import { selectActiveDocument, useStudioDocumentStore } from "@/entities/vdoc-document";
import { revealCanvasElement } from "@/shared/lib";

import { blankCountByPage, countFillableSlots, listBlankSlots, nextBlankAfter } from "./blankSlots";

/** 활성 문서의 빈 칸 목록 + "다음 빈칸으로" 이동. */
export function useBlankSlots() {
  const doc = useStudioDocumentStore(selectActiveDocument);
  const queue = useAiStagingStore((s) => s.queue);
  const blanks = useMemo(() => listBlankSlots(doc, stagedSlotIds(queue, doc?.docId)), [doc, queue]);
  const byPage = useMemo(() => blankCountByPage(blanks), [blanks]);
  const fillable = useMemo(() => countFillableSlots(doc), [doc]);

  const goNext = () => {
    const current = useSlotSelectionStore.getState().selectedSlotId;
    const next = nextBlankAfter(blanks, current);
    if (!next) return;
    const store = useStudioDocumentStore.getState();
    if (store.activePageId !== next.pageId) store.setActivePageId(next.pageId);
    useSlotSelectionStore.getState().setSelectedSlotId(next.slotId);
    revealCanvasElement({ slotId: next.slotId, fallbackPageId: next.pageId });
  };

  return { blanks, byPage, fillable, goNext };
}
