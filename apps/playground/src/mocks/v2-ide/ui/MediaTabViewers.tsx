import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Copy,
  Crosshair,
  ExternalLink,
  FileImage,
  FileText,
  Maximize,
  MousePointerClick,
  Sparkles,
  Trash2,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { PdfDocumentViewer, type PdfUserMarkDraft } from "@vibe/ref-canvas/ui";
import { basename, type VaultPort } from "@vibe/vault-core";
import type { EditorSelectionSnapshot } from "@vibe/workspace-layout/core";
import type { V2AiWorkspace } from "@vibe/ai-vault";

import { DeckSourceBadge } from "./DeckSourceBadge";

import {
  addUserResourceMark,
  clearResourceHighlight,
  clearResourceMarks,
  clearResourceViewerState,
  focusResourceMark,
  hydrateVaultResourceMarks,
  reportResourceViewerState,
  requestAttachResourceMarkToAi,
  removeResourceMark,
  setActiveResourceMarkSet,
  stepResourceMarkFocus,
  subscribeResourceHighlight,
  subscribeResourceMarks,
  type ResourceAnnotationMark,
  type ResourceHighlightRequest,
  type ResourceMarkTone,
  type ResourceMarksSnapshot,
} from "../model/resourceHighlightBus";

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

const CIRCLED_NUMS = ["①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩", "⑪", "⑫"];
const formatMarkNum = (mark: ResourceAnnotationMark): string =>
  mark.author === "ai" ? `AI ${CIRCLED_NUMS[mark.index - 1] ?? mark.index}` : `나 #${mark.index}`;

const PILL_TONE: Record<ResourceMarkTone, string> = {
  evidence: "border-emerald-400/45 bg-emerald-500/15 text-emerald-200 hover:bg-emerald-500/25",
  warning: "border-rose-400/45 bg-rose-500/15 text-rose-200 hover:bg-rose-500/25",
  question: "border-sky-400/45 bg-sky-500/15 text-sky-200 hover:bg-sky-500/25",
  highlight: "border-amber-400/45 bg-amber-500/15 text-amber-200 hover:bg-amber-500/25",
  user: "border-violet-400/45 bg-violet-500/15 text-violet-200 hover:bg-violet-500/25",
};

const BOX_TONE: Record<ResourceMarkTone, { box: string; focused: string; badge: string }> = {
  evidence: {
    box: "border-emerald-400/90 bg-emerald-400/16",
    focused: "border-emerald-300 bg-emerald-400/26 ring-2 ring-emerald-300/75",
    badge: "bg-emerald-500 text-slate-950",
  },
  warning: {
    box: "border-rose-400/90 bg-rose-500/18",
    focused: "border-rose-300 bg-rose-500/28 ring-2 ring-rose-300/75",
    badge: "bg-rose-500 text-white",
  },
  question: {
    box: "border-sky-400/90 bg-sky-400/18",
    focused: "border-sky-300 bg-sky-400/28 ring-2 ring-sky-300/75",
    badge: "bg-sky-500 text-slate-950",
  },
  highlight: {
    box: "border-amber-400/90 bg-amber-400/18",
    focused: "border-amber-300 bg-amber-400/28 ring-2 ring-amber-300/75",
    badge: "bg-amber-400 text-slate-950",
  },
  user: {
    box: "border-violet-400/90 bg-violet-500/16",
    focused: "border-violet-300 bg-violet-500/26 ring-2 ring-violet-300/80",
    badge: "bg-violet-500 text-white",
  },
};

function buildResourceCitationTag(path: string, mark: ResourceAnnotationMark): string {
  const fname = basename(path);
  const pagePart = mark.page ? `#p${mark.page}` : "";
  const bboxPart = mark.bbox ? `@bbox(${mark.bbox.join(",")})` : "";
  const loc = `${pagePart}${bboxPart}`.trim();
  const quote = (mark.quoteText || mark.label || "").replace(/\s+/g, " ").trim().slice(0, 100);
  return quote
    ? `<<resource: [[${fname}]]${loc ? ` ${loc}` : ""} | ${quote}>>`
    : `<<resource: [[${fname}]]${loc ? ` ${loc}` : ""}>>`;
}

function cropImageElement(
  img: HTMLImageElement,
  bbox: readonly [number, number, number, number],
  point?: readonly [number, number]
): string | undefined {
  const natW = img.naturalWidth;
  const natH = img.naturalHeight;
  if (natW <= 0 || natH <= 0) return undefined;
  const [y0, x0, y1, x1] = bbox;
  const sx = Math.max(0, Math.floor((x0 / 1000) * natW));
  const sy = Math.max(0, Math.floor((y0 / 1000) * natH));
  const sw = Math.max(8, Math.min(natW - sx, Math.ceil(((x1 - x0) / 1000) * natW)));
  const sh = Math.max(8, Math.min(natH - sy, Math.ceil(((y1 - y0) / 1000) * natH)));
  const ratio = Math.min(1, 1024 / Math.max(sw, sh));
  const outW = Math.max(1, Math.round(sw * ratio));
  const outH = Math.max(1, Math.round(sh * ratio));

  const off = document.createElement("canvas");
  off.width = outW;
  off.height = outH;
  const ctx = off.getContext("2d");
  if (!ctx) return undefined;
  ctx.drawImage(img, sx, sy, sw, sh, 0, 0, outW, outH);
  if (point) {
    const px = ((point[1] - x0) / Math.max(1, x1 - x0)) * outW;
    const py = ((point[0] - y0) / Math.max(1, y1 - y0)) * outH;
    ctx.strokeStyle = "#ef4444";
    ctx.lineWidth = Math.max(2, Math.round(Math.min(outW, outH) * 0.015));
    const r = Math.max(10, Math.round(Math.min(outW, outH) * 0.06));
    ctx.beginPath();
    ctx.arc(px, py, r, 0, Math.PI * 2);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(px - r * 1.4, py);
    ctx.lineTo(px + r * 1.4, py);
    ctx.moveTo(px, py - r * 1.4);
    ctx.lineTo(px, py + r * 1.4);
    ctx.stroke();
  }
  try {
    return off.toDataURL("image/png");
  } catch {
    return undefined;
  }
}

const LiveMarksStrip: React.FC<{
  readonly path: string;
  readonly snapshot: ResourceMarksSnapshot;
  readonly onFocus: (id: string) => void;
  readonly onAttach: (mark: ResourceAnnotationMark) => void;
  readonly onClearAi: () => void;
  readonly onClearAll: () => void;
}> = ({ path, snapshot, onFocus, onAttach, onClearAi, onClearAll }) => {
  if (snapshot.marks.length === 0) return null;
  const markSets = snapshot.markSets ?? [];
  const activeSetId = snapshot.activeMarkSetId ?? null;
  const visibleMarks = activeSetId
    ? snapshot.marks.filter((m) => m.markSetId === activeSetId)
    : snapshot.marks;
  const aiCount = snapshot.marks.filter((m) => m.author === "ai").length;
  const focusedIdx = visibleMarks.findIndex((m) => m.id === snapshot.focusedMarkId);
  return (
    <div
      data-testid="resource-live-marks-bar"
      className="flex shrink-0 flex-col gap-1 border-b border-white/10 bg-[#1c1e24] px-2.5 py-1.5 text-[11px]"
    >
      {markSets.length > 0 && (
        <div className="flex items-center gap-1 overflow-x-auto pb-0.5 text-[10px]" data-testid="resource-lens-bar">
          <span className="shrink-0 font-semibold text-violet-300">렌즈:</span>
          <button
            type="button"
            onClick={() => setActiveResourceMarkSet(path, null)}
            className={`shrink-0 rounded border px-1.5 py-0.5 ${
              activeSetId === null
                ? "border-violet-400/60 bg-violet-500/20 text-violet-100"
                : "border-white/10 text-slate-400 hover:text-slate-200"
            }`}
          >
            전체 ({snapshot.marks.length})
          </button>
          {markSets.map((ms) => (
            <button
              key={ms.id}
              type="button"
              onClick={() => setActiveResourceMarkSet(path, ms.id)}
              className={`shrink-0 rounded border px-1.5 py-0.5 ${
                activeSetId === ms.id
                  ? "border-violet-400/60 bg-violet-500/25 text-violet-100"
                  : "border-white/10 text-slate-400 hover:text-slate-200"
              }`}
              title={`읽기 렌즈: ${ms.title} (${ms.count}건)`}
            >
              {ms.title} ({ms.count})
            </button>
          ))}
        </div>
      )}
      <div className="flex items-center justify-between gap-2">
        <div className="flex shrink-0 items-center gap-0.5">
          <button
            type="button"
            onClick={() => {
              const hit = stepResourceMarkFocus(path, -1);
              if (hit) onFocus(hit.id);
            }}
            className="rounded border border-white/10 px-1.5 py-0.5 text-[10px] text-slate-300 hover:bg-white/10"
            title="이전 마크로 이동"
          >
            ‹
          </button>
          <span className="px-1 font-code text-[10px] text-slate-400">
            {focusedIdx >= 0 ? focusedIdx + 1 : 0}/{visibleMarks.length}
          </span>
          <button
            type="button"
            onClick={() => {
              const hit = stepResourceMarkFocus(path, 1);
              if (hit) onFocus(hit.id);
            }}
            className="rounded border border-white/10 px-1.5 py-0.5 text-[10px] text-slate-300 hover:bg-white/10"
            title="다음 마크로 이동"
          >
            ›
          </button>
        </div>
        <div className="flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto">
          {visibleMarks.map((mark) => {
            const active = mark.id === snapshot.focusedMarkId;
            return (
              <button
                key={mark.id}
                type="button"
                onClick={() => onFocus(mark.id)}
                onDoubleClick={() => onAttach(mark)}
                title={`${mark.group ? `[${mark.group}] ` : ""}${mark.note || mark.quoteText || mark.label} (클릭: 이동 · 더블클릭: AI 첨부)`}
                className={`flex shrink-0 items-center gap-1 rounded border px-1.5 py-0.5 text-[10.5px] transition-all ${
                  PILL_TONE[mark.tone]
                } ${active ? "ring-1 ring-white/75" : ""}`}
              >
                <span className="font-code font-semibold">{formatMarkNum(mark)}</span>
                {mark.page ? <span className="font-code opacity-80">p.{mark.page}</span> : null}
                {mark.group ? <span className="rounded bg-black/25 px-1 text-[9.5px] opacity-85">{mark.group}</span> : null}
                <span className="max-w-[140px] truncate">{mark.label}</span>
              </button>
            );
          })}
        </div>
        <div className="flex shrink-0 items-center gap-1 text-[10.5px]">
          {aiCount > 0 && (
            <button
              type="button"
              onClick={onClearAi}
              className="rounded px-1.5 py-0.5 text-slate-400 hover:bg-white/10 hover:text-slate-100"
              title="AI 마킹만 지우기"
            >
              AI 지우기
            </button>
          )}
          <button
            type="button"
            onClick={onClearAll}
            className="rounded p-0.5 text-slate-400 hover:bg-white/10 hover:text-rose-300"
            title="모든 마킹 지우기"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>
    </div>
  );
};

export interface MediaTabViewerProps {
  readonly vault: VaultPort;
  readonly path: string;
  readonly reportSelection?: (sel: EditorSelectionSnapshot | null) => void;
  /** 있으면 PDF 툴바에 지식 덱 연결 · 사용 ON/OFF 를 보인다 */
  readonly ai?: V2AiWorkspace;
}

export const ImageTabViewer: React.FC<MediaTabViewerProps> = ({ vault, path, reportSelection }) => {
  const [zoom, setZoom] = useState<number | "fit">("fit");
  const [pointingEnabled, setPointingEnabled] = useState(true);
  const [highlight, setHighlight] = useState<ResourceHighlightRequest | null>(null);
  const [marksSnap, setMarksSnap] = useState<ResourceMarksSnapshot>({ marks: [], focusedMarkId: null });
  const [dragRect, setDragRect] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  const dragStartRef = useRef<{ xPct: number; yPct: number; clientX: number; clientY: number } | null>(null);

  const node = vault.getNode(path);
  const srcUrl = vault.getBinaryUrl ? vault.getBinaryUrl(path) : null;
  const sizeLabel = node?.kind === "file" ? formatBytes(node.size) : "";

  useEffect(() => subscribeResourceHighlight(path, (req) => setHighlight(req)), [path]);
  useEffect(() => subscribeResourceMarks(path, (snap) => setMarksSnap(snap)), [path]);
  useEffect(() => {
    reportResourceViewerState({ path, kind: "image" });
    return () => clearResourceViewerState(path);
  }, [path]);

  const reportMarkSelection = useCallback(
    (mark: ResourceAnnotationMark) => {
      reportSelection?.({
        resourceId: path,
        kind: "canvas-nodes",
        summary: `${basename(path)} · ${mark.label}`,
        text: mark.note || mark.quoteText || mark.label,
        bbox: mark.bbox,
        cropDataUrl: mark.cropDataUrl,
        mimeType: "image/png",
      });
    },
    [path, reportSelection]
  );

  const toPct = (clientX: number, clientY: number) => {
    const el = stageRef.current;
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    return {
      xPct: Math.max(0, Math.min(100, ((clientX - rect.left) / rect.width) * 100)),
      yPct: Math.max(0, Math.min(100, ((clientY - rect.top) / rect.height) * 100)),
    };
  };

  const handlePointerDown = (ev: React.PointerEvent<HTMLDivElement>) => {
    if (!pointingEnabled || ev.button !== 0) return;
    if ((ev.target as HTMLElement | null)?.closest("[data-img-mark-ui='true']")) return;
    const pt = toPct(ev.clientX, ev.clientY);
    if (!pt) return;
    dragStartRef.current = { ...pt, clientX: ev.clientX, clientY: ev.clientY };
    setDragRect({ x0: pt.xPct, y0: pt.yPct, x1: pt.xPct, y1: pt.yPct });
    try {
      ev.currentTarget.setPointerCapture(ev.pointerId);
    } catch {
      // ignore
    }
  };

  const handlePointerMove = (ev: React.PointerEvent<HTMLDivElement>) => {
    const start = dragStartRef.current;
    if (!start) return;
    const pt = toPct(ev.clientX, ev.clientY);
    if (!pt) return;
    setDragRect({
      x0: Math.min(start.xPct, pt.xPct),
      y0: Math.min(start.yPct, pt.yPct),
      x1: Math.max(start.xPct, pt.xPct),
      y1: Math.max(start.yPct, pt.yPct),
    });
  };

  const handlePointerUp = (ev: React.PointerEvent<HTMLDivElement>) => {
    const start = dragStartRef.current;
    if (!start) return;
    dragStartRef.current = null;
    const endPt = toPct(ev.clientX, ev.clientY) ?? { xPct: start.xPct, yPct: start.yPct };
    const distPx = Math.hypot(ev.clientX - start.clientX, ev.clientY - start.clientY);
    setDragRect(null);

    const clamp = (v: number) => Math.max(0, Math.min(1000, Math.round(v)));
    let bbox: readonly [number, number, number, number];
    let point: readonly [number, number] | undefined;
    if (distPx < 10) {
      const py = clamp(endPt.yPct * 10);
      const px = clamp(endPt.xPct * 10);
      point = [py, px];
      bbox = [Math.max(0, py - 120), Math.max(0, px - 180), Math.min(1000, py + 120), Math.min(1000, px + 180)];
    } else {
      const y0 = clamp(Math.min(start.yPct, endPt.yPct) * 10);
      const x0 = clamp(Math.min(start.xPct, endPt.xPct) * 10);
      const y1 = clamp(Math.max(start.yPct, endPt.yPct) * 10);
      const x1 = clamp(Math.max(start.xPct, endPt.xPct) * 10);
      if (y1 - y0 < 6 || x1 - x0 < 6) return;
      bbox = [y0, x0, y1, x1];
    }

    const cropDataUrl = imgRef.current ? cropImageElement(imgRef.current, bbox, point) : undefined;
    const mark = addUserResourceMark(path, {
      bbox,
      point,
      label: point ? "지정 포인트" : "선택 영역",
      cropDataUrl,
    });
    reportMarkSelection(mark);
  };

  return (
    <div className="flex h-full w-full flex-col overflow-hidden bg-[var(--obs-bg-primary,#1e1e1e)]">
      <div className="flex h-8 shrink-0 select-none items-center justify-between border-b border-[var(--obs-border-subtle,#2d2d2d)] bg-[var(--obs-bg-secondary,#262626)] px-3 text-[11px] text-[var(--obs-text-muted,#b3b3b3)]">
        <span className="flex min-w-0 items-center gap-1.5 truncate">
          <FileImage className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
          <span className="truncate font-code">{path}</span>
          {sizeLabel && (
            <span className="shrink-0 text-[10px] text-[var(--obs-text-faint,#666666)]">
              ({sizeLabel})
            </span>
          )}
        </span>

        <div className="flex shrink-0 items-center gap-1">
          <button
            type="button"
            onClick={() => setPointingEnabled((v) => !v)}
            className={`mr-1 flex items-center gap-1 rounded border px-2 py-0.5 text-[10.5px] ${
              pointingEnabled
                ? "border-violet-400/50 bg-violet-500/20 text-violet-200"
                : "border-white/10 text-slate-400 hover:text-slate-200"
            }`}
            title="이미지 위를 드래그(영역 지정) 또는 클릭(포인트 찍기)해 AI와 함께 분석"
          >
            <MousePointerClick className="h-3 w-3" />
            <span>{pointingEnabled ? "포인팅 ON" : "포인팅 OFF"}</span>
          </button>
          <button
            type="button"
            onClick={() => setZoom((z) => (z === "fit" ? 75 : Math.max(25, z - 25)))}
            title="Zoom out"
            className="rounded p-1 hover:bg-[var(--obs-bg-hover,rgba(255,255,255,0.067))]"
          >
            <ZoomOut className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setZoom("fit")}
            title="Fit to viewport"
            className="flex items-center gap-1 rounded px-1.5 py-0.5 font-code text-[10.5px] hover:bg-[var(--obs-bg-hover,rgba(255,255,255,0.067))]"
          >
            <Maximize className="h-3 w-3" />
            <span>{zoom === "fit" ? "Fit" : `${zoom}%`}</span>
          </button>
          <button
            type="button"
            onClick={() => setZoom((z) => (z === "fit" ? 125 : Math.min(300, z + 25)))}
            title="Zoom in"
            className="rounded p-1 hover:bg-[var(--obs-bg-hover,rgba(255,255,255,0.067))]"
          >
            <ZoomIn className="h-3.5 w-3.5" />
          </button>
          {srcUrl && (
            <a
              href={srcUrl}
              target="_blank"
              rel="noreferrer"
              title="Open raw image in browser tab"
              className="ml-1 rounded p-1 hover:bg-[var(--obs-bg-hover,rgba(255,255,255,0.067))]"
            >
              <ExternalLink className="h-3.5 w-3.5" />
            </a>
          )}
        </div>
      </div>

      <LiveMarksStrip
        path={path}
        snapshot={marksSnap}
        onFocus={(id) => {
          focusResourceMark(path, id);
          const hit = marksSnap.marks.find((m) => m.id === id);
          if (hit) reportMarkSelection(hit);
        }}
        onAttach={(mark) => requestAttachResourceMarkToAi(mark)}
        onClearAi={() => clearResourceMarks(path, "ai")}
        onClearAll={() => clearResourceMarks(path)}
      />

      {highlight && (
        <div
          data-testid="image-resource-highlight-banner"
          className="flex shrink-0 items-center justify-between gap-2 border-b border-amber-500/40 bg-amber-500/15 px-3 py-1.5 text-[11.5px] text-amber-100"
        >
          <div className="flex min-w-0 items-center gap-2">
            <Crosshair className="h-3.5 w-3.5 shrink-0 text-amber-300" />
            <span className="font-semibold text-amber-200">
              🖼 이미지 영역 하이라이트
              {highlight.bbox ? ` · bbox(${highlight.bbox.join(",")})` : ""}
            </span>
            {highlight.quoteText && (
              <span className="truncate text-amber-100/85">“{highlight.quoteText}”</span>
            )}
          </div>
          <button
            type="button"
            onClick={() => clearResourceHighlight(path)}
            className="shrink-0 rounded p-0.5 text-amber-200/80 hover:bg-amber-500/20 hover:text-white"
            title="하이라이트 해제"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      <div className="flex min-h-0 flex-1 items-center justify-center overflow-auto bg-[#16171a] p-6">
        {srcUrl ? (
          <div
            ref={stageRef}
            onPointerDown={handlePointerDown}
            onPointerMove={handlePointerMove}
            onPointerUp={handlePointerUp}
            onPointerCancel={() => {
              dragStartRef.current = null;
              setDragRect(null);
            }}
            className={`relative inline-block max-h-full max-w-full select-none ${
              pointingEnabled ? "cursor-crosshair" : ""
            }`}
          >
            <img
              ref={imgRef}
              src={srcUrl}
              alt={path}
              crossOrigin="anonymous"
              draggable={false}
              className="block rounded shadow-lg"
              style={
                zoom === "fit"
                  ? { maxWidth: "100%", maxHeight: "calc(100vh - 200px)", objectFit: "contain" }
                  : { width: `${zoom}%`, height: "auto", maxWidth: "none" }
              }
            />
            {dragRect && dragRect.x1 - dragRect.x0 > 0.5 && dragRect.y1 - dragRect.y0 > 0.5 && (
              <div
                className="pointer-events-none absolute z-30 rounded border-2 border-dashed border-violet-400 bg-violet-500/20"
                style={{
                  left: `${dragRect.x0}%`,
                  top: `${dragRect.y0}%`,
                  width: `${dragRect.x1 - dragRect.x0}%`,
                  height: `${dragRect.y1 - dragRect.y0}%`,
                }}
              />
            )}
            {highlight?.bbox && (
              <div
                data-testid="image-bbox-highlight-box"
                style={{
                  top: `${highlight.bbox[0] / 10}%`,
                  left: `${highlight.bbox[1] / 10}%`,
                  height: `${Math.max(2, (highlight.bbox[2] - highlight.bbox[0]) / 10)}%`,
                  width: `${Math.max(2, (highlight.bbox[3] - highlight.bbox[1]) / 10)}%`,
                }}
                className="pointer-events-none absolute rounded border-2 border-amber-400 bg-amber-400/22 shadow-[0_0_18px_rgba(251,191,36,0.45)]"
              >
                {highlight.quoteText && (
                  <span className="absolute -top-6 left-0 whitespace-nowrap rounded bg-amber-500 px-1.5 py-0.5 text-[10.5px] font-semibold text-slate-950 shadow">
                    {highlight.quoteText}
                  </span>
                )}
              </div>
            )}
            {marksSnap.marks.map((mark) => {
              if (!mark.bbox) return null;
              const isFocused = mark.id === marksSnap.focusedMarkId;
              const tone = BOX_TONE[mark.tone] ?? BOX_TONE.evidence;
              return (
                <div
                  key={mark.id}
                  data-img-mark-ui="true"
                  onClick={(ev) => {
                    ev.stopPropagation();
                    focusResourceMark(path, mark.id);
                    reportMarkSelection(mark);
                  }}
                  style={{
                    top: `${mark.bbox[0] / 10}%`,
                    left: `${mark.bbox[1] / 10}%`,
                    height: `${Math.max(2, (mark.bbox[2] - mark.bbox[0]) / 10)}%`,
                    width: `${Math.max(2, (mark.bbox[3] - mark.bbox[1]) / 10)}%`,
                  }}
                  className={`absolute cursor-pointer rounded border-2 ${
                    isFocused ? `z-20 ${tone.focused}` : `z-10 ${tone.box}`
                  }`}
                >
                  <div className={`absolute -top-5 left-0 flex items-center gap-1 whitespace-nowrap rounded px-1.5 py-0.5 text-[10px] font-semibold shadow ${tone.badge}`}>
                    <span className="font-code">{formatMarkNum(mark)}</span>
                    <span>{mark.label}</span>
                  </div>
                  {isFocused && (
                    <div
                      onClick={(ev) => ev.stopPropagation()}
                      className="absolute top-full right-0 z-30 mt-1 flex items-center gap-1 rounded-md border border-white/15 bg-[#1e2028]/95 px-1.5 py-1 text-[10.5px] text-slate-200 shadow-xl"
                    >
                      <button
                        type="button"
                        onClick={() => requestAttachResourceMarkToAi(mark)}
                        className="flex items-center gap-1 rounded bg-violet-500/85 px-2 py-0.5 font-medium text-white hover:bg-violet-500"
                      >
                        <Sparkles className="h-3 w-3" />
                        <span>AI에 질문</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          void navigator.clipboard?.writeText(buildResourceCitationTag(path, mark));
                        }}
                        className="rounded p-0.5 text-slate-300 hover:bg-white/10"
                        title="인용 복사"
                      >
                        <Copy className="h-3 w-3" />
                      </button>
                      <button
                        type="button"
                        onClick={() => removeResourceMark(path, mark.id)}
                        className="rounded p-0.5 text-slate-400 hover:bg-rose-500/20 hover:text-rose-300"
                        title="삭제"
                      >
                        <Trash2 className="h-3 w-3" />
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        ) : (
          <div className="text-[12px] text-[var(--obs-text-faint,#666666)]">
            Binary streaming is available when mounted via a local/remote Vault adapter.
          </div>
        )}
      </div>
    </div>
  );
};

export const PdfTabViewer: React.FC<MediaTabViewerProps> = ({ vault, path, reportSelection, ai }) => {
  const [highlight, setHighlight] = useState<ResourceHighlightRequest | null>(null);
  const [marksSnap, setMarksSnap] = useState<ResourceMarksSnapshot>({ marks: [], focusedMarkId: null });
  const node = vault.getNode(path);
  const srcUrl = vault.getBinaryUrl ? vault.getBinaryUrl(path) : null;
  const sizeLabel = node?.kind === "file" ? formatBytes(node.size) : "";

  useEffect(() => subscribeResourceHighlight(path, (req) => setHighlight(req)), [path]);
  useEffect(() => {
    const unsub = subscribeResourceMarks(path, (snap) => setMarksSnap(snap));
    void hydrateVaultResourceMarks(path);
    return unsub;
  }, [path]);
  useEffect(() => {
    reportResourceViewerState({ path, kind: "pdf", activePage: 1 });
    return () => clearResourceViewerState(path);
  }, [path]);

  const visiblePdfMarks = marksSnap.activeMarkSetId
    ? marksSnap.marks.filter((m) => m.markSetId === marksSnap.activeMarkSetId)
    : marksSnap.marks;

  const handleActivePageChange = useCallback(
    (page: number, totalPages: number) => {
      reportResourceViewerState({ path, kind: "pdf", activePage: page, totalPages });
    },
    [path]
  );

  const reportMarkSelection = useCallback(
    (mark: ResourceAnnotationMark) => {
      reportSelection?.({
        resourceId: path,
        kind: "canvas-nodes",
        summary: `${basename(path)}${mark.page ? ` p.${mark.page}` : ""} · ${mark.label}`,
        text: mark.quoteText || mark.note || mark.label,
        page: mark.page,
        bbox: mark.bbox,
        cropDataUrl: mark.cropDataUrl,
        mimeType: "image/png",
      });
    },
    [path, reportSelection]
  );

  const handleUserMarkCreate = useCallback(
    (draft: PdfUserMarkDraft) => {
      const snippet = draft.extractedText.slice(0, 32);
      const label = snippet
        ? `${snippet}${draft.extractedText.length > 32 ? "…" : ""}`
        : draft.point
          ? `p.${draft.page} 포인트`
          : `p.${draft.page} 선택 영역`;
      const created = addUserResourceMark(path, {
        page: draft.page,
        bbox: draft.bbox,
        point: draft.point,
        quoteText: draft.extractedText || undefined,
        label,
        cropDataUrl: draft.cropDataUrl,
      });
      reportMarkSelection(created);
    },
    [path, reportMarkSelection]
  );

  const handleSelectMark = useCallback(
    (markId: string) => {
      focusResourceMark(path, markId);
      const hit = marksSnap.marks.find((m) => m.id === markId);
      if (hit) reportMarkSelection(hit);
    },
    [path, marksSnap.marks, reportMarkSelection]
  );

  const handleAttachMarkToAi = useCallback(
    (markId: string) => {
      const hit = marksSnap.marks.find((m) => m.id === markId);
      if (hit) requestAttachResourceMarkToAi(hit);
    },
    [marksSnap.marks]
  );

  const handleCopyMarkCitation = useCallback(
    (markId: string) => {
      const hit = marksSnap.marks.find((m) => m.id === markId);
      if (hit) {
        void navigator.clipboard?.writeText(buildResourceCitationTag(path, hit));
      }
    },
    [path, marksSnap.marks]
  );

  return (
    <div className="flex h-full w-full flex-col overflow-hidden bg-[var(--obs-bg-primary,#1e1e1e)]">
      <div className="flex h-8 shrink-0 select-none items-center justify-between border-b border-[var(--obs-border-subtle,#2d2d2d)] bg-[var(--obs-bg-secondary,#262626)] px-3 text-[11px] text-[var(--obs-text-muted,#b3b3b3)]">
        <span className="flex min-w-0 items-center gap-1.5 truncate">
          <FileText className="h-3.5 w-3.5 shrink-0 text-rose-400" />
          <span className="truncate font-code">{path}</span>
          {sizeLabel && (
            <span className="shrink-0 text-[10px] text-[var(--obs-text-faint,#666666)]">
              ({sizeLabel})
            </span>
          )}
        </span>
        {srcUrl && (
          <a
            href={srcUrl}
            target="_blank"
            rel="noreferrer"
            className="flex shrink-0 items-center gap-1 rounded px-2 py-0.5 text-[11px] hover:bg-[var(--obs-bg-hover,rgba(255,255,255,0.067))] hover:text-[var(--obs-text-normal,#dadada)]"
          >
            <ExternalLink className="h-3 w-3" />
            <span>Open PDF</span>
          </a>
        )}
      </div>

      <LiveMarksStrip
        path={path}
        snapshot={marksSnap}
        onFocus={handleSelectMark}
        onAttach={(mark) => requestAttachResourceMarkToAi(mark)}
        onClearAi={() => clearResourceMarks(path, "ai")}
        onClearAll={() => clearResourceMarks(path)}
      />

      {highlight && (
        <div
          data-testid="pdf-resource-highlight-banner"
          className="flex shrink-0 items-center justify-between gap-2 border-b border-amber-500/40 bg-amber-500/15 px-3 py-1.5 text-[11.5px] text-amber-100"
        >
          <div className="flex min-w-0 items-center gap-2">
            <Crosshair className="h-3.5 w-3.5 shrink-0 text-amber-300" />
            <span className="font-semibold text-amber-200">
              📕 PDF 하이라이트{highlight.page ? ` · p.${highlight.page}` : ""}
              {highlight.bbox ? " · 영역" : ""}
            </span>
            {highlight.quoteText && (
              <span className="truncate text-amber-100/85">“{highlight.quoteText}”</span>
            )}
          </div>
          <button
            type="button"
            onClick={() => clearResourceHighlight(path)}
            className="shrink-0 rounded p-0.5 text-amber-200/80 hover:bg-amber-500/20 hover:text-white"
            title="하이라이트 해제"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      <div className="min-h-0 flex-1 overflow-hidden bg-[#16171a]">
        {srcUrl ? (
          <PdfDocumentViewer
            url={srcUrl}
            highlight={
              highlight
                ? {
                    id: highlight.id,
                    page: highlight.page,
                    bbox: highlight.bbox,
                    quoteText: highlight.quoteText,
                  }
                : null
            }
            marks={visiblePdfMarks}
            focusedMarkId={marksSnap.focusedMarkId}
            onActivePageChange={handleActivePageChange}
            onUserMarkCreate={handleUserMarkCreate}
            onSelectMark={handleSelectMark}
            onDeleteMark={(id) => removeResourceMark(path, id)}
            onAttachMarkToAi={handleAttachMarkToAi}
            onCopyMarkCitation={handleCopyMarkCitation}
            toolbarExtra={ai ? <DeckSourceBadge ai={ai} path={path} /> : null}
          />
        ) : (
          <div className="flex h-full items-center justify-center text-[12px] text-[var(--obs-text-faint,#666666)]">
            PDF streaming is available when mounted via a local/remote Vault adapter.
          </div>
        )}
      </div>
    </div>
  );
};
