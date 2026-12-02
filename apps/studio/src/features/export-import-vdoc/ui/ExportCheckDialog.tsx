import React, { useEffect, useMemo, useState } from "react";
import { create } from "zustand";
import { ArrowRight, ClipboardCheck, PartyPopper, X } from "lucide-react";

import { useAiStagingStore } from "@/entities/ai-staging";
import { useSlotSelectionStore } from "@/entities/slot";
import { selectActiveDocument, useStudioDocumentStore } from "@/entities/vdoc-document";
import { revealCanvasElement } from "@/shared/lib";

import { buildExportChecks, type ExportCheckItem } from "../model/exportCheck";
import { useExportImportVdoc } from "../model/useExportImportVdoc";

/**
 * N5 (내보내기 직전 점검) + N7 (재미는 끝나는 순간에) 호스트.
 * - 점검할 것이 없으면 바로 내보낸다 (불필요한 확인창 = 슬러지).
 * - 있으면 최대 3개 항목을 보여 주고 항목마다 체크해야 내보내기가 풀린다.
 * - 내보내면 "완성" 알림을 잠깐 띄운다 — 첫 내보내기는 크게, 이후엔 짧게.
 */
const EXPORT_COUNT_KEY = "vds.export.count";

interface ExportFlowState {
  checkOpen: boolean;
  celebrate: "first" | "again" | null;
  setCheckOpen: (open: boolean) => void;
  setCelebrate: (kind: "first" | "again" | null) => void;
}

export const useExportFlowStore = create<ExportFlowState>((set) => ({
  checkOpen: false,
  celebrate: null,
  setCheckOpen: (checkOpen) => set({ checkOpen }),
  setCelebrate: (celebrate) => set({ celebrate }),
}));

function bumpExportCount(): number {
  try {
    const n = Number(localStorage.getItem(EXPORT_COUNT_KEY) ?? "0") + 1;
    localStorage.setItem(EXPORT_COUNT_KEY, String(n));
    return n;
  } catch {
    return 2;
  }
}

/** 파일 메뉴의 내보내기가 부르는 입구: 점검할 게 없으면 바로 내보낸다. */
export function useGuardedExport() {
  const { exportCurrentVDoc } = useExportImportVdoc();
  return () => {
    const doc = selectActiveDocument(useStudioDocumentStore.getState());
    if (!doc) return;
    const checks = buildExportChecks(doc, useAiStagingStore.getState().queue);
    if (checks.length > 0) {
      useExportFlowStore.getState().setCheckOpen(true);
      return;
    }
    exportCurrentVDoc();
    useExportFlowStore.getState().setCelebrate(bumpExportCount() === 1 ? "first" : "again");
  };
}

export const ExportFlowHost: React.FC = () => {
  const checkOpen = useExportFlowStore((s) => s.checkOpen);
  const celebrate = useExportFlowStore((s) => s.celebrate);
  const setCelebrate = useExportFlowStore((s) => s.setCelebrate);

  useEffect(() => {
    if (!celebrate) return;
    const t = window.setTimeout(() => setCelebrate(null), celebrate === "first" ? 3200 : 1800);
    return () => window.clearTimeout(t);
  }, [celebrate, setCelebrate]);

  return (
    <>
      {checkOpen && <ExportCheckDialog />}
      {celebrate && (
        <div
          role="status"
          data-testid="export-celebrate"
          className="fixed left-1/2 top-16 -translate-x-1/2 z-[130] rounded-2xl bg-white border border-slate-200 shadow-2xl px-5 py-3 flex items-center gap-3"
        >
          <PartyPopper className="w-5 h-5 text-[var(--vds-accent)]" />
          <div>
            <div className="text-[13px] font-semibold text-slate-900">
              {celebrate === "first" ? "완성! 첫 문서를 내보냈어요" : "내보냈어요"}
            </div>
            {celebrate === "first" && <div className="text-[11.5px] text-slate-500">다음엔 시작 도우미에서 "작년 문서 고쳐 쓰기"도 해 보세요.</div>}
          </div>
        </div>
      )}
    </>
  );
};

const ExportCheckDialog: React.FC = () => {
  const doc = useStudioDocumentStore(selectActiveDocument);
  const queue = useAiStagingStore((s) => s.queue);
  const setCheckOpen = useExportFlowStore((s) => s.setCheckOpen);
  const setCelebrate = useExportFlowStore((s) => s.setCelebrate);
  const { exportCurrentVDoc } = useExportImportVdoc();
  const items = useMemo(() => (doc ? buildExportChecks(doc, queue) : []), [doc, queue]);
  const [checked, setChecked] = useState<Record<string, boolean>>({});
  const allChecked = items.every((i) => checked[i.kind]);
  const close = () => setCheckOpen(false);

  const goTo = (item: ExportCheckItem) => {
    close();
    if (item.kind === "staged") {
      useAiStagingStore.getState().setReviewOpen(true);
      return;
    }
    if (!item.firstSlotId) return;
    const store = useStudioDocumentStore.getState();
    if (item.firstPageId && store.activePageId !== item.firstPageId) store.setActivePageId(item.firstPageId);
    useSlotSelectionStore.getState().setSelectedSlotId(item.firstSlotId);
    revealCanvasElement({ slotId: item.firstSlotId, fallbackPageId: item.firstPageId });
  };

  return (
    <div data-testid="export-check" className="fixed inset-0 z-[120] bg-slate-900/40 flex items-center justify-center p-4" onClick={close}>
      <div role="dialog" aria-label="내보내기 전 확인" onClick={(e) => e.stopPropagation()} className="w-[440px] max-w-full rounded-2xl bg-white border border-slate-200 shadow-2xl p-5">
        <div className="flex items-start justify-between">
          <div className="flex items-center gap-1.5 text-[14px] font-semibold text-slate-900">
            <ClipboardCheck className="w-4 h-4" /> 내보내기 전에 {items.length}가지만 확인해요
          </div>
          <button type="button" onClick={close} title="닫기" className="p-1 rounded hover:bg-slate-100 text-slate-400 cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>
        <p className="mt-0.5 text-[11.5px] text-slate-500">직접 보고 확인했다는 체크가 있어야 내보낼 수 있어요.</p>

        <div className="mt-3 space-y-2">
          {items.map((item) => (
            <label
              key={item.kind}
              data-testid={`export-check-${item.kind}`}
              className={`flex items-start gap-2 rounded-xl border p-2.5 cursor-pointer ${checked[item.kind] ? "border-emerald-200 bg-emerald-50/60" : "border-slate-200"}`}
            >
              <input
                type="checkbox"
                checked={Boolean(checked[item.kind])}
                onChange={(e) => setChecked((c) => ({ ...c, [item.kind]: e.target.checked }))}
                className="mt-0.5"
              />
              <span className="min-w-0 flex-1">
                <span className="block text-[12.5px] font-semibold text-slate-800">{item.title}</span>
                <span className="block text-[11px] text-slate-500 truncate">{item.detail}</span>
              </span>
              <button
                type="button"
                onClick={(e) => {
                  e.preventDefault();
                  goTo(item);
                }}
                className="shrink-0 text-[11px] text-[var(--vds-accent)] hover:underline inline-flex items-center gap-0.5 cursor-pointer"
              >
                보러 가기 <ArrowRight className="w-3 h-3" />
              </button>
            </label>
          ))}
        </div>

        <div className="mt-4 flex justify-end gap-2">
          <button type="button" onClick={close} className="h-8 px-3 rounded-lg border border-slate-200 text-[12px] text-slate-600 hover:bg-slate-50 cursor-pointer">
            나중에
          </button>
          <button
            type="button"
            data-testid="export-check-confirm"
            disabled={!allChecked}
            onClick={() => {
              exportCurrentVDoc();
              close();
              setCelebrate(bumpExportCount() === 1 ? "first" : "again");
            }}
            className="h-8 px-4 rounded-lg bg-[var(--vds-accent)] hover:bg-[var(--vds-accent-hover)] text-white text-[12px] font-semibold cursor-pointer disabled:opacity-40 disabled:cursor-default"
          >
            확인했어요, 내보내기
          </button>
        </div>
      </div>
    </div>
  );
};
