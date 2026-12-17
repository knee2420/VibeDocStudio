import React, { useEffect, useMemo, useRef, useState } from "react";
import { MemoryVaultAdapter } from "@vibe/vault-core";
import { ObsidianMarkdownEditor, type MarkdownSelectionReport } from "@vibe/markdown-editor/ui";
import {
  PdfDocumentViewer,
  type PdfAnnotationMark,
  type PdfHighlightTarget,
  type PdfMarkTone,
  type PdfUserMarkDraft,
} from "@vibe/ref-canvas/ui";
import { Save, Sparkles } from "lucide-react";

import {
  buildVaultRawUrl,
  saveVaultFile,
  type V3EngineId,
  type V3VaultFilePayload,
} from "../model/v3KernelClient";

const IMAGE_EXTS = [".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".avif"];

function isImagePath(p: string): boolean {
  const lower = p.toLowerCase();
  return IMAGE_EXTS.some((ext) => lower.endsWith(ext));
}

export interface PairSelectionAttachPayload {
  readonly kind: "region" | "file";
  readonly surface: "markdown" | "pdf";
  readonly path: string;
  readonly label: string;
  readonly preview: string;
  readonly lines?: [number, number];
  readonly page?: number;
  readonly bbox?: number[];
}

export interface V3PairResourceEditorProps {
  readonly engine: V3EngineId;
  readonly vaultRoot: string;
  readonly file: V3VaultFilePayload | null;
  readonly focusedPage: number | null;
  readonly onActivePageChange?: (page: number) => void;
  readonly onOpenLinkTarget: (targetPath: string) => void;
  readonly onAttachSelectionToAi: (payload: PairSelectionAttachPayload) => void;
}

export const V3PairResourceEditor: React.FC<V3PairResourceEditorProps> = ({
  engine,
  vaultRoot,
  file,
  focusedPage,
  onActivePageChange,
  onOpenLinkTarget,
  onAttachSelectionToAi,
}) => {
  const [saveState, setSaveState] = useState<"saved" | "saving" | "error">("saved");
  const [activeSetId, setActiveSetId] = useState<string>("all");
  const [mdSelection, setMdSelection] = useState<MarkdownSelectionReport | null>(null);
  const mdSelSnapRef = useRef<MarkdownSelectionReport | null>(null);
  const [userPdfMarks, setUserPdfMarks] = useState<PdfAnnotationMark[]>([]);
  const saveTimerRef = useRef<number | null>(null);
  const hydratingRef = useRef(false);

  const mdVault = useMemo(() => new MemoryVaultAdapter(), []);

  useEffect(() => {
    setMdSelection(null);
    setUserPdfMarks([]);
    if (!file || file.kind !== "text") return;
    hydratingRef.current = true;
    try {
      mdVault.write(file.path, file.text ?? "");
    } finally {
      hydratingRef.current = false;
    }
    setSaveState("saved");
  }, [file, mdVault]);

  useEffect(() => {
    if (!file || file.kind !== "text" || !vaultRoot) return;
    const unsub = mdVault.subscribe((ev) => {
      if (hydratingRef.current) return;
      const evPath = ev.type === "modify" ? ev.path : ev.type === "create" ? ev.node.path : null;
      if (evPath === file.path) {
        const nextText = mdVault.read(file.path);
        setSaveState("saving");
        if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current);
        saveTimerRef.current = window.setTimeout(() => {
          void saveVaultFile(engine, vaultRoot, file.path, nextText)
            .then(() => setSaveState("saved"))
            .catch(() => setSaveState("error"));
        }, 400);
      }
    });
    return () => {
      unsub();
      if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current);
    };
  }, [engine, file, mdVault, vaultRoot]);

  const aiMarkSets = useMemo(() => Object.values(file?.marks?.aiMarkSets ?? {}), [file]);
  const pdfMarks = useMemo<PdfAnnotationMark[]>(() => {
    const out: PdfAnnotationMark[] = [];
    let idx = 1;
    for (const set of aiMarkSets) {
      if (activeSetId !== "all" && set.markSetId !== activeSetId) continue;
      for (const mk of set.marks) {
        const bbox =
          Array.isArray(mk.bbox) && mk.bbox.length === 4
            ? ([mk.bbox[0], mk.bbox[1], mk.bbox[2], mk.bbox[3]] as const)
            : undefined;
        out.push({
          id: `${set.markSetId}:${idx}`,
          author: "ai",
          index: idx++,
          page: mk.page,
          bbox,
          quoteText: mk.quote,
          label: mk.label,
          note: mk.note,
          tone: (mk.tone as PdfMarkTone) || "evidence",
        });
      }
    }
    return [...out, ...userPdfMarks];
  }, [activeSetId, aiMarkSets, userPdfMarks]);

  const pdfHighlight = useMemo<PdfHighlightTarget | null>(() => {
    if (!focusedPage) return null;
    const match = pdfMarks.find((m) => m.page === focusedPage);
    return {
      page: focusedPage,
      bbox: match?.bbox,
      quoteText: match?.quoteText,
    };
  }, [focusedPage, pdfMarks]);

  const handleUserMarkCreate = (draft: PdfUserMarkDraft) => {
    if (!file) return;
    const idx = userPdfMarks.length + 1;
    const mark: PdfAnnotationMark = {
      id: `user:${Date.now()}`,
      author: "user",
      index: idx,
      page: draft.page,
      bbox: draft.bbox,
      point: draft.point,
      quoteText: draft.extractedText,
      label: draft.extractedText.slice(0, 24) || `p.${draft.page} 영역 #${idx}`,
      tone: "user",
    };
    setUserPdfMarks((prev) => [...prev, mark]);
    onAttachSelectionToAi({
      kind: "region",
      surface: "pdf",
      path: file.path,
      page: draft.page,
      bbox: [...draft.bbox],
      label: `${file.path.split("/").pop()} p.${draft.page}`,
      preview: draft.extractedText || `p.${draft.page} bbox(${draft.bbox.join(",")})`,
    });
  };

  if (!file) {
    return (
      <div className="flex h-full items-center justify-center bg-(--obs-bg-primary) text-xs text-slate-500">
        좌측 파일 탐색기에서 `.md` · `.pdf` · 이미지를 선택하면 정품 에디터/뷰어로 열립니다.
      </div>
    );
  }

  if (file.kind === "pdf") {
    const pdfUrl = buildVaultRawUrl(engine, vaultRoot, file.path);
    return (
      <div className="flex h-full flex-col bg-(--obs-bg-primary) overflow-hidden">
        <div className="flex items-center justify-between gap-2 border-b border-slate-800 bg-slate-900/70 px-3 py-1.5 text-[11px]">
          <span className="font-mono text-slate-300 truncate">{file.path}</span>
          <div className="flex items-center gap-1.5 shrink-0">
            {aiMarkSets.length > 0 ? (
              <select
                value={activeSetId}
                onChange={(e) => setActiveSetId(e.target.value)}
                className="rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 text-[10px] text-emerald-200"
              >
                <option value="all">전체 AI 마크 ({pdfMarks.length})</option>
                {aiMarkSets.map((s) => (
                  <option key={s.markSetId} value={s.markSetId}>
                    {s.title} ({s.marks.length})
                  </option>
                ))}
              </select>
            ) : null}
            {focusedPage ? (
              <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] text-emerald-200">
                p.{focusedPage}
              </span>
            ) : null}
          </div>
        </div>
        <div className="flex-1 min-h-0 overflow-hidden">
          <PdfDocumentViewer
            key={pdfUrl}
            url={pdfUrl}
            highlight={pdfHighlight}
            marks={pdfMarks}
            onActivePageChange={(p) => onActivePageChange?.(p)}
            onUserMarkCreate={handleUserMarkCreate}
            onAttachMarkToAi={(markId) => {
              const mk = pdfMarks.find((m) => m.id === markId);
              if (!mk) return;
              onAttachSelectionToAi({
                kind: "region",
                surface: "pdf",
                path: file.path,
                page: mk.page,
                bbox: mk.bbox ? [...mk.bbox] : undefined,
                label: `${file.path.split("/").pop()} ${mk.page ? `p.${mk.page}` : ""}`.trim(),
                preview: mk.quoteText || mk.label,
              });
            }}
          />
        </div>
      </div>
    );
  }

  if (isImagePath(file.path)) {
    return (
      <div className="flex h-full flex-col bg-(--obs-bg-primary) overflow-hidden">
        <div className="border-b border-slate-800 bg-slate-900/70 px-3 py-1.5 text-[11px] font-mono text-slate-300">
          {file.path}
        </div>
        <div className="flex-1 overflow-auto flex items-center justify-center p-4">
          <img
            src={buildVaultRawUrl(engine, vaultRoot, file.path)}
            alt={file.path}
            className="max-h-full max-w-full rounded border border-slate-700 object-contain"
          />
        </div>
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col bg-(--obs-bg-primary) overflow-hidden">
      <div className="flex items-center justify-between gap-2 border-b border-slate-800 bg-slate-900/70 px-3 py-1.5 text-[11px]">
        <div className="flex items-center gap-2 min-w-0">
          <span className="font-mono text-slate-300 truncate">{file.path}</span>
          <span
            className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] ${
              saveState === "saving"
                ? "bg-amber-500/20 text-amber-300"
                : saveState === "error"
                  ? "bg-rose-500/20 text-rose-300"
                  : "bg-emerald-500/15 text-emerald-300"
            }`}
          >
            <Save className="h-2.5 w-2.5" />
            {saveState === "saving" ? "저장 중..." : saveState === "error" ? "저장 실패" : "자동 저장됨"}
          </span>
        </div>

        {mdSelection && mdSelection.text.trim() ? (
          <button
            type="button"
            data-outline-tree=""
            onMouseDown={(e) => {
              e.preventDefault();
              e.stopPropagation();
              mdSelSnapRef.current = mdSelection;
            }}
            onClick={(e) => {
              e.stopPropagation();
              const sel = mdSelSnapRef.current ?? mdSelection;
              mdSelSnapRef.current = null;
              if (!sel) return;
              onAttachSelectionToAi({
                kind: "region",
                surface: "markdown",
                path: file.path,
                lines: [sel.lineRange[0], sel.lineRange[1]],
                label: `${file.path.split("/").pop()} L${sel.lineRange[0]}-L${sel.lineRange[1]}`,
                preview: sel.text.slice(0, 120),
              });
            }}
            className="inline-flex items-center gap-1 rounded bg-emerald-600/85 px-2 py-0.5 text-[10px] font-medium text-white hover:bg-emerald-500 shrink-0 cursor-pointer"
          >
            <Sparkles className="h-3 w-3" />
            선택 줄 L{mdSelection.lineRange[0]}-L{mdSelection.lineRange[1]} AI 첨부
          </button>
        ) : null}
      </div>
      <div className="flex-1 min-h-0 overflow-hidden">
        <ObsidianMarkdownEditor
          key={`${vaultRoot}:${file.path}`}
          vault={mdVault}
          path={file.path}
          initialMode="live-preview"
          onSelectionChange={(sel) => setMdSelection(sel)}
          onOpenLink={(target) => onOpenLinkTarget(target)}
          onOpenResource={(rawTag) => {
            const m = rawTag.match(/<<\s*resource\s*:\s*([^|>]+)/i);
            if (m) {
              const target = m[1]
                .replace(/\[\[|\]\]/g, "")
                .replace(/#p\d+|#L\d+(?:-L?\d+)?|[@#]bbox\([^)]*\)/gi, "")
                .trim();
              if (target) onOpenLinkTarget(target);
            }
          }}
        />
      </div>
    </div>
  );
};
