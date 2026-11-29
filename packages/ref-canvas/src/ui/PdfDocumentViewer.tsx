import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  ChevronLeft,
  ChevronRight,
  Copy,
  Crosshair,
  Loader2,
  Maximize,
  MousePointerClick,
  Sparkles,
  Trash2,
  ZoomIn,
  ZoomOut,
} from "lucide-react";

type PdfJsModule = typeof import("pdfjs-dist");
type PdfDocumentProxy = Awaited<ReturnType<PdfJsModule["getDocument"]>["promise"]>;
type PdfPageProxy = Awaited<ReturnType<PdfDocumentProxy["getPage"]>>;

let pdfJsPromise: Promise<PdfJsModule> | null = null;
const docCache = new Map<string, Promise<PdfDocumentProxy>>();

async function loadPdfJs(): Promise<PdfJsModule> {
  if (!pdfJsPromise) {
    pdfJsPromise = import("pdfjs-dist").then((mod) => {
      try {
        mod.GlobalWorkerOptions.workerSrc = new URL(
          "pdfjs-dist/build/pdf.worker.min.mjs",
          import.meta.url
        ).toString();
      } catch {
        mod.GlobalWorkerOptions.workerSrc = `https://unpkg.com/pdfjs-dist@${mod.version}/build/pdf.worker.min.mjs`;
      }
      return mod;
    });
  }
  return pdfJsPromise;
}

async function getCachedPdfDocument(url: string): Promise<PdfDocumentProxy> {
  const existing = docCache.get(url);
  if (existing) return existing;
  const promise = loadPdfJs()
    .then((pdfjs) => pdfjs.getDocument({ url, withCredentials: false }).promise)
    .catch((err) => {
      docCache.delete(url);
      throw err;
    });
  docCache.set(url, promise);
  return promise;
}

export interface PdfHighlightTarget {
  readonly id?: string;
  readonly page?: number;
  /** 0..1000 normalized `[ymin, xmin, ymax, xmax]` */
  readonly bbox?: readonly [number, number, number, number];
  readonly quoteText?: string;
}

export type PdfMarkTone = "evidence" | "warning" | "question" | "highlight" | "user";

export interface PdfAnnotationMark {
  readonly id: string;
  readonly author: "ai" | "user";
  readonly index: number;
  readonly page?: number;
  /** 0..1000 normalized `[ymin, xmin, ymax, xmax]` */
  readonly bbox?: readonly [number, number, number, number];
  /** 0..1000 normalized `[y, x]` for click point markers */
  readonly point?: readonly [number, number];
  readonly quoteText?: string;
  readonly label: string;
  readonly note?: string;
  readonly tone: PdfMarkTone;
}

export interface PdfUserMarkDraft {
  readonly page: number;
  readonly bbox: readonly [number, number, number, number];
  readonly point?: readonly [number, number];
  readonly extractedText: string;
  readonly cropDataUrl?: string;
}

export interface PdfDocumentViewerProps {
  readonly url: string;
  readonly highlight?: PdfHighlightTarget | null;
  readonly marks?: readonly PdfAnnotationMark[];
  readonly focusedMarkId?: string | null;
  readonly onActivePageChange?: (page: number, totalPages: number) => void;
  readonly onUserMarkCreate?: (draft: PdfUserMarkDraft) => void;
  readonly onSelectMark?: (markId: string) => void;
  readonly onDeleteMark?: (markId: string) => void;
  readonly onAttachMarkToAi?: (markId: string) => void;
  readonly onCopyMarkCitation?: (markId: string) => void;
  /** 툴바 오른쪽(포인팅 버튼 앞)에 앱이 끼워 넣는 요소 — 예: 지식 덱 연결 · 사용 ON/OFF */
  readonly toolbarExtra?: React.ReactNode;
}

interface HighlightBoxPct {
  readonly topPct: number;
  readonly leftPct: number;
  readonly widthPct: number;
  readonly heightPct: number;
}

interface TextItemLike {
  readonly str?: string;
  readonly transform?: readonly number[];
  readonly width?: number;
  readonly height?: number;
}

const CIRCLED_NUMS = ["①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩", "⑪", "⑫"];
const formatMarkIndex = (author: "ai" | "user", index: number): string =>
  author === "ai" ? (CIRCLED_NUMS[index - 1] ?? `${index}`) : `#${index}`;

const TONE_STYLES: Record<
  PdfMarkTone,
  { readonly box: string; readonly focusedBox: string; readonly badge: string; readonly dot: string }
> = {
  evidence: {
    box: "border-emerald-400/90 bg-emerald-400/16",
    focusedBox: "border-emerald-300 bg-emerald-400/26 ring-2 ring-emerald-300/75 shadow-[0_0_20px_rgba(52,211,153,0.45)]",
    badge: "bg-emerald-500 text-slate-950",
    dot: "bg-emerald-400",
  },
  warning: {
    box: "border-rose-400/90 bg-rose-500/18",
    focusedBox: "border-rose-300 bg-rose-500/28 ring-2 ring-rose-300/75 shadow-[0_0_20px_rgba(251,113,133,0.48)]",
    badge: "bg-rose-500 text-white",
    dot: "bg-rose-400",
  },
  question: {
    box: "border-sky-400/90 bg-sky-400/18",
    focusedBox: "border-sky-300 bg-sky-400/28 ring-2 ring-sky-300/75 shadow-[0_0_20px_rgba(56,189,248,0.45)]",
    badge: "bg-sky-500 text-slate-950",
    dot: "bg-sky-400",
  },
  highlight: {
    box: "border-amber-400/90 bg-amber-400/18",
    focusedBox: "border-amber-300 bg-amber-400/28 ring-2 ring-amber-300/75 shadow-[0_0_20px_rgba(251,191,36,0.45)]",
    badge: "bg-amber-400 text-slate-950",
    dot: "bg-amber-400",
  },
  user: {
    box: "border-violet-400/90 bg-violet-500/16",
    focusedBox: "border-violet-300 bg-violet-500/26 ring-2 ring-violet-300/80 shadow-[0_0_20px_rgba(167,139,250,0.5)]",
    badge: "bg-violet-500 text-white",
    dot: "bg-violet-400",
  },
};

function clamp1000(v: number): number {
  return Math.max(0, Math.min(1000, Math.round(v)));
}

async function computeTextMatchBoxes(
  page: PdfPageProxy,
  quoteText: string
): Promise<HighlightBoxPct[]> {
  const needle = quoteText.replace(/\s+/g, " ").trim().toLowerCase();
  if (!needle) return [];

  const content = await page.getTextContent();
  const baseViewport = page.getViewport({ scale: 1 });
  const pageW = Math.max(1, baseViewport.width);
  const pageH = Math.max(1, baseViewport.height);

  const items: Array<{ text: string; start: number; end: number; item: TextItemLike }> = [];
  let joined = "";
  for (const raw of content.items as TextItemLike[]) {
    const str = (raw.str ?? "").replace(/\s+/g, " ");
    if (!str) continue;
    const start = joined.length;
    joined += str;
    const end = joined.length;
    items.push({ text: str, start, end, item: raw });
    if (!str.endsWith(" ")) joined += " ";
  }

  const hay = joined.toLowerCase();
  let matchStart = hay.indexOf(needle);
  let matchLen = needle.length;
  if (matchStart < 0) {
    const compactNeedle = needle.replace(/\s+/g, "");
    const tokens = needle.split(/\s+/).filter((t) => t.length >= 2);
    for (const tok of tokens) {
      const idx = hay.indexOf(tok);
      if (idx >= 0) {
        matchStart = idx;
        matchLen = tok.length;
        break;
      }
    }
    if (matchStart < 0 && compactNeedle.length >= 4) {
      const prefix = compactNeedle.slice(0, Math.min(8, compactNeedle.length));
      const idx = hay.replace(/\s+/g, "").indexOf(prefix);
      if (idx >= 0) {
        const hitItem = items.find((it) => it.text.toLowerCase().includes(prefix.slice(0, 3)));
        if (hitItem) {
          matchStart = hitItem.start;
          matchLen = hitItem.end - hitItem.start;
        }
      }
    }
  }
  if (matchStart < 0) return [];
  const matchEnd = matchStart + matchLen;

  const boxes: HighlightBoxPct[] = [];
  for (const entry of items) {
    if (entry.end <= matchStart || entry.start >= matchEnd) continue;
    const tr = entry.item.transform;
    if (!tr || tr.length < 6) continue;
    const x = tr[4];
    const y = tr[5];
    const fontH = Math.max(8, Math.abs(entry.item.height ?? Math.hypot(tr[2], tr[3]) ?? 12));
    const itemW = Math.max(10, entry.item.width ?? entry.text.length * fontH * 0.55);
    const rect = baseViewport.convertToViewportRectangle([x, y, x + itemW, y + fontH]);
    const x0 = Math.min(rect[0], rect[2]);
    const x1 = Math.max(rect[0], rect[2]);
    const y0 = Math.min(rect[1], rect[3]);
    const y1 = Math.max(rect[1], rect[3]);
    boxes.push({
      leftPct: Math.max(0, (x0 / pageW) * 100),
      topPct: Math.max(0, (y0 / pageH) * 100),
      widthPct: Math.min(100, Math.max(1.2, ((x1 - x0) / pageW) * 100)),
      heightPct: Math.min(100, Math.max(1.2, ((y1 - y0) / pageH) * 100)),
    });
  }
  return boxes;
}

function unionBoxesToBBox1000(boxes: readonly HighlightBoxPct[]): readonly [number, number, number, number] | null {
  if (boxes.length === 0) return null;
  let y0 = 1000;
  let x0 = 1000;
  let y1 = 0;
  let x1 = 0;
  for (const b of boxes) {
    y0 = Math.min(y0, b.topPct * 10);
    x0 = Math.min(x0, b.leftPct * 10);
    y1 = Math.max(y1, (b.topPct + b.heightPct) * 10);
    x1 = Math.max(x1, (b.leftPct + b.widthPct) * 10);
  }
  return [clamp1000(y0), clamp1000(x0), clamp1000(y1), clamp1000(x1)];
}

async function extractTextInBBox(
  page: PdfPageProxy,
  bbox: readonly [number, number, number, number]
): Promise<string> {
  const [by0, bx0, by1, bx1] = bbox;
  const content = await page.getTextContent();
  const baseVp = page.getViewport({ scale: 1 });
  const pageW = Math.max(1, baseVp.width);
  const pageH = Math.max(1, baseVp.height);

  const hits: Array<{ y: number; x: number; text: string }> = [];
  for (const raw of content.items as TextItemLike[]) {
    const str = (raw.str ?? "").trim();
    if (!str || !raw.transform || raw.transform.length < 6) continue;
    const x = raw.transform[4];
    const y = raw.transform[5];
    const fontH = Math.max(8, Math.abs(raw.height ?? Math.hypot(raw.transform[2], raw.transform[3]) ?? 12));
    const itemW = Math.max(8, raw.width ?? str.length * fontH * 0.55);
    const rect = baseVp.convertToViewportRectangle([x, y, x + itemW, y + fontH]);
    const ix0 = (Math.min(rect[0], rect[2]) / pageW) * 1000;
    const ix1 = (Math.max(rect[0], rect[2]) / pageW) * 1000;
    const iy0 = (Math.min(rect[1], rect[3]) / pageH) * 1000;
    const iy1 = (Math.max(rect[1], rect[3]) / pageH) * 1000;
    if (ix1 >= bx0 - 4 && ix0 <= bx1 + 4 && iy1 >= by0 - 4 && iy0 <= by1 + 4) {
      hits.push({ y: iy0, x: ix0, text: str });
    }
  }
  hits.sort((a, b) => (Math.abs(a.y - b.y) > 8 ? a.y - b.y : a.x - b.x));
  return hits.map((h) => h.text).join(" ").replace(/\s+/g, " ").trim();
}

function cropCanvasRegion(
  canvas: HTMLCanvasElement,
  bbox: readonly [number, number, number, number],
  point?: readonly [number, number]
): string | undefined {
  if (canvas.width <= 0 || canvas.height <= 0) return undefined;
  const [y0, x0, y1, x1] = bbox;
  const sx = Math.max(0, Math.floor((x0 / 1000) * canvas.width));
  const sy = Math.max(0, Math.floor((y0 / 1000) * canvas.height));
  const sw = Math.max(8, Math.min(canvas.width - sx, Math.ceil(((x1 - x0) / 1000) * canvas.width)));
  const sh = Math.max(8, Math.min(canvas.height - sy, Math.ceil(((y1 - y0) / 1000) * canvas.height)));

  const maxSide = 1024;
  const ratio = Math.min(1, maxSide / Math.max(sw, sh));
  const outW = Math.max(1, Math.round(sw * ratio));
  const outH = Math.max(1, Math.round(sh * ratio));

  const off = document.createElement("canvas");
  off.width = outW;
  off.height = outH;
  const ctx = off.getContext("2d");
  if (!ctx) return undefined;
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, outW, outH);
  ctx.drawImage(canvas, sx, sy, sw, sh, 0, 0, outW, outH);

  // 클릭 포인팅인 경우 크롭 이미지 위에 선명한 빨간 포인터 링/십자선을 그려 비전 모델이 정확한 지점을 보게 한다
  if (point) {
    const px = ((point[1] - x0) / Math.max(1, x1 - x0)) * outW;
    const py = ((point[0] - y0) / Math.max(1, y1 - y0)) * outH;
    ctx.save();
    ctx.strokeStyle = "#ef4444";
    ctx.lineWidth = Math.max(2, Math.round(Math.min(outW, outH) * 0.014));
    const r = Math.max(10, Math.round(Math.min(outW, outH) * 0.06));
    ctx.beginPath();
    ctx.arc(px, py, r, 0, Math.PI * 2);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(px - r * 1.45, py);
    ctx.lineTo(px + r * 1.45, py);
    ctx.moveTo(px, py - r * 1.45);
    ctx.lineTo(px, py + r * 1.45);
    ctx.stroke();
    ctx.fillStyle = "#ef4444";
    ctx.beginPath();
    ctx.arc(px, py, Math.max(3, r * 0.25), 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  try {
    return off.toDataURL("image/png");
  } catch {
    return undefined;
  }
}

interface DragRectPct {
  readonly x0: number;
  readonly y0: number;
  readonly x1: number;
  readonly y1: number;
}

const PdfSinglePageCanvas: React.FC<{
  readonly pdfDoc: PdfDocumentProxy;
  readonly pageNumber: number;
  readonly renderWidth: number;
  readonly highlight?: PdfHighlightTarget | null;
  readonly isTargetPage: boolean;
  readonly pageMarks: readonly PdfAnnotationMark[];
  readonly focusedMarkId?: string | null;
  readonly interactiveMarking: boolean;
  readonly onUserMarkCreate?: (draft: PdfUserMarkDraft) => void;
  readonly onSelectMark?: (markId: string) => void;
  readonly onDeleteMark?: (markId: string) => void;
  readonly onAttachMarkToAi?: (markId: string) => void;
  readonly onCopyMarkCitation?: (markId: string) => void;
  readonly registerRef: (pageNum: number, el: HTMLDivElement | null) => void;
}> = ({
  pdfDoc,
  pageNumber,
  renderWidth,
  highlight,
  isTargetPage,
  pageMarks,
  focusedMarkId,
  interactiveMarking,
  onUserMarkCreate,
  onSelectMark,
  onDeleteMark,
  onAttachMarkToAi,
  onCopyMarkCitation,
  registerRef,
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const pageProxyRef = useRef<PdfPageProxy | null>(null);
  const [aspect, setAspect] = useState(595 / 842);
  const [textBoxes, setTextBoxes] = useState<HighlightBoxPct[]>([]);
  const [resolvedMarkBoxes, setResolvedMarkBoxes] = useState<
    Record<string, readonly [number, number, number, number]>
  >({});
  const [dragRect, setDragRect] = useState<DragRectPct | null>(null);
  const dragStartRef = useRef<{ xPct: number; yPct: number; clientX: number; clientY: number } | null>(null);

  const marksNeedingQuoteMatchKey = useMemo(
    () =>
      pageMarks
        .filter((m) => !m.bbox && Boolean(m.quoteText))
        .map((m) => `${m.id}:${m.quoteText}`)
        .join("|"),
    [pageMarks]
  );

  useEffect(() => {
    let cancelled = false;
    let renderTask: { cancel(): void; promise: Promise<unknown> } | null = null;

    void pdfDoc
      .getPage(pageNumber)
      .then(async (page) => {
        if (cancelled) return;
        pageProxyRef.current = page;
        const baseVp = page.getViewport({ scale: 1 });
        setAspect(baseVp.width / Math.max(1, baseVp.height));

        const canvas = canvasRef.current;
        if (!canvas) return;
        const ctx = canvas.getContext("2d");
        if (!ctx) return;

        const dpr = Math.min(2, window.devicePixelRatio || 1);
        const scale = (Math.max(200, renderWidth) / Math.max(1, baseVp.width)) * dpr;
        const vp = page.getViewport({ scale });
        canvas.width = Math.max(1, Math.floor(vp.width));
        canvas.height = Math.max(1, Math.floor(vp.height));

        const task = page.render({ canvas, canvasContext: ctx, viewport: vp });
        renderTask = task;
        await task.promise;

        if (!cancelled && isTargetPage && highlight?.quoteText) {
          const matched = await computeTextMatchBoxes(page, highlight.quoteText);
          if (!cancelled) setTextBoxes(matched);
        } else if (!cancelled) {
          setTextBoxes([]);
        }
      })
      .catch(() => {
        // Ignore cancellation / transient render errors
      });

    return () => {
      cancelled = true;
      try {
        renderTask?.cancel();
      } catch {
        // ignore
      }
    };
  }, [pdfDoc, pageNumber, renderWidth, isTargetPage, highlight?.quoteText, highlight?.id]);

  // Quote-only AI marks -> resolve approximate bbox on this page via pdf.js text layer
  useEffect(() => {
    if (!marksNeedingQuoteMatchKey) {
      setResolvedMarkBoxes({});
      return;
    }
    let cancelled = false;
    void pdfDoc
      .getPage(pageNumber)
      .then(async (page) => {
        const next: Record<string, readonly [number, number, number, number]> = {};
        for (const m of pageMarks) {
          if (m.bbox || !m.quoteText) continue;
          const boxes = await computeTextMatchBoxes(page, m.quoteText);
          const merged = unionBoxesToBBox1000(boxes);
          if (merged) next[m.id] = merged;
        }
        if (!cancelled) setResolvedMarkBoxes(next);
      })
      .catch(() => {
        // Ignore
      });
    return () => {
      cancelled = true;
    };
  }, [pdfDoc, pageNumber, pageMarks, marksNeedingQuoteMatchKey]);

  const toPct = (clientX: number, clientY: number): { xPct: number; yPct: number } | null => {
    const el = containerRef.current;
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    return {
      xPct: Math.max(0, Math.min(100, ((clientX - rect.left) / rect.width) * 100)),
      yPct: Math.max(0, Math.min(100, ((clientY - rect.top) / rect.height) * 100)),
    };
  };

  const handlePointerDown = (ev: React.PointerEvent<HTMLDivElement>) => {
    if (!interactiveMarking || !onUserMarkCreate || ev.button !== 0) return;
    if ((ev.target as HTMLElement | null)?.closest("[data-pdf-mark-ui='true']")) return;
    const pt = toPct(ev.clientX, ev.clientY);
    if (!pt) return;
    dragStartRef.current = { ...pt, clientX: ev.clientX, clientY: ev.clientY };
    setDragRect({ x0: pt.xPct, y0: pt.yPct, x1: pt.xPct, y1: pt.yPct });
    try {
      ev.currentTarget.setPointerCapture(ev.pointerId);
    } catch {
      // Ignore synthetic events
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

  const finalizePointer = (ev: React.PointerEvent<HTMLDivElement>) => {
    const start = dragStartRef.current;
    if (!start) return;
    dragStartRef.current = null;
    const endPt = toPct(ev.clientX, ev.clientY) ?? { xPct: start.xPct, yPct: start.yPct };
    const distPx = Math.hypot(ev.clientX - start.clientX, ev.clientY - start.clientY);
    setDragRect(null);
    if (!onUserMarkCreate) return;

    let bbox: readonly [number, number, number, number];
    let point: readonly [number, number] | undefined;

    if (distPx < 10) {
      // 단순 클릭: 포인트 마커 + 주변 문맥 크롭 영역 자동 산출
      const py = clamp1000(endPt.yPct * 10);
      const px = clamp1000(endPt.xPct * 10);
      point = [py, px];
      bbox = [
        Math.max(0, py - 95),
        Math.max(0, px - 240),
        Math.min(1000, py + 95),
        Math.min(1000, px + 240),
      ];
    } else {
      const y0 = clamp1000(Math.min(start.yPct, endPt.yPct) * 10);
      const x0 = clamp1000(Math.min(start.xPct, endPt.xPct) * 10);
      const y1 = clamp1000(Math.max(start.yPct, endPt.yPct) * 10);
      const x1 = clamp1000(Math.max(start.xPct, endPt.xPct) * 10);
      if (y1 - y0 < 6 || x1 - x0 < 6) return;
      bbox = [y0, x0, y1, x1];
    }

    const canvas = canvasRef.current;
    const cropDataUrl = canvas ? cropCanvasRegion(canvas, bbox, point) : undefined;
    const pageProxy = pageProxyRef.current;

    void (async () => {
      let extractedText = "";
      try {
        const pg = pageProxy ?? (await pdfDoc.getPage(pageNumber));
        extractedText = await extractTextInBBox(pg, bbox);
      } catch {
        extractedText = "";
      }
      onUserMarkCreate({
        page: pageNumber,
        bbox,
        point,
        extractedText,
        cropDataUrl,
      });
    })();
  };

  const heightPx = Math.round(renderWidth / Math.max(0.2, aspect));
  const hasFocusedMarkOnPage = pageMarks.some((m) => m.id === focusedMarkId);

  return (
    <div
      ref={(el) => {
        containerRef.current = el;
        registerRef(pageNumber, el);
      }}
      data-pdf-page={pageNumber}
      data-highlighted-page={isTargetPage || hasFocusedMarkOnPage ? "true" : undefined}
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={finalizePointer}
      onPointerCancel={() => {
        dragStartRef.current = null;
        setDragRect(null);
      }}
      style={{ width: `${renderWidth}px`, height: `${heightPx}px` }}
      className={`relative mx-auto shrink-0 select-none overflow-visible rounded bg-white shadow-xl transition-shadow ${
        interactiveMarking && onUserMarkCreate ? "cursor-crosshair" : ""
      } ${
        isTargetPage || hasFocusedMarkOnPage
          ? "ring-2 ring-amber-400 shadow-[0_0_24px_rgba(251,191,36,0.28)]"
          : ""
      }`}
    >
      <canvas ref={canvasRef} className="block h-full w-full rounded" />

      <span className="pointer-events-none absolute top-2 right-2 rounded bg-slate-900/75 px-1.5 py-0.5 font-code text-[10px] text-slate-200">
        p.{pageNumber}
      </span>

      {/* Legacy single-quote TextLayer highlight overlays */}
      {isTargetPage &&
        textBoxes.map((b, idx) => (
          <div
            key={idx}
            data-testid="pdf-text-highlight-box"
            style={{
              top: `${b.topPct}%`,
              left: `${b.leftPct}%`,
              width: `${b.widthPct}%`,
              height: `${b.heightPct}%`,
            }}
            className="pointer-events-none absolute rounded-[2px] border border-amber-500/80 bg-amber-300/45 mix-blend-multiply"
          />
        ))}

      {/* Legacy explicit BBox highlight (`#p3@bbox(...)`) */}
      {isTargetPage && highlight?.bbox && (
        <div
          data-testid="pdf-bbox-highlight-box"
          style={{
            top: `${highlight.bbox[0] / 10}%`,
            left: `${highlight.bbox[1] / 10}%`,
            height: `${Math.max(1.5, (highlight.bbox[2] - highlight.bbox[0]) / 10)}%`,
            width: `${Math.max(2, (highlight.bbox[3] - highlight.bbox[1]) / 10)}%`,
          }}
          className="pointer-events-none absolute rounded border-2 border-amber-500 bg-amber-400/20 ring-2 ring-amber-300/60"
        >
          {highlight.quoteText && (
            <span className="absolute -top-5 left-0 max-w-[320px] truncate rounded bg-amber-600 px-1.5 py-0.5 font-code text-[10px] font-semibold text-white shadow">
              {highlight.quoteText}
            </span>
          )}
        </div>
      )}

      {/* Live drag marquee */}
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

      {/* Shared Live Co-Reading Marks (AI + User) */}
      {pageMarks.map((mark) => {
        const effBox = mark.bbox ?? resolvedMarkBoxes[mark.id];
        const isFocused = mark.id === focusedMarkId;
        const style = TONE_STYLES[mark.tone] ?? TONE_STYLES.evidence;
        const badgeNum = formatMarkIndex(mark.author, mark.index);
        const topPct = effBox ? effBox[0] / 10 : 6;
        const leftPct = effBox ? effBox[1] / 10 : 4;
        const heightBoxPct = effBox ? Math.max(1.8, (effBox[2] - effBox[0]) / 10) : 5;
        const widthBoxPct = effBox ? Math.max(2.5, (effBox[3] - effBox[1]) / 10) : 92;
        const placeLabelBelow = topPct < 10;

        return (
          <div
            key={mark.id}
            data-pdf-mark-ui="true"
            data-testid={`pdf-annotation-mark-${mark.author}`}
            onClick={(ev) => {
              ev.stopPropagation();
              onSelectMark?.(mark.id);
            }}
            style={{
              top: `${topPct}%`,
              left: `${leftPct}%`,
              width: `${widthBoxPct}%`,
              height: `${heightBoxPct}%`,
            }}
            className={`group absolute cursor-pointer rounded border-2 transition-all ${
              isFocused ? `z-20 ${style.focusedBox}` : `z-10 ${style.box} hover:z-20`
            }`}
          >
            {/* Point marker crosshair for click-point marks */}
            {mark.point && effBox && (
              <span
                className="pointer-events-none absolute flex h-5 w-5 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border-2 border-rose-500 bg-rose-500/25 shadow"
                style={{
                  top: `${((mark.point[0] - effBox[0]) / Math.max(1, effBox[2] - effBox[0])) * 100}%`,
                  left: `${((mark.point[1] - effBox[1]) / Math.max(1, effBox[3] - effBox[1])) * 100}%`,
                }}
              >
                <span className="h-1.5 w-1.5 rounded-full bg-rose-500" />
              </span>
            )}

            {/* Numbered Claim/User Pill Badge */}
            <div
              className={`absolute left-0 flex max-w-[320px] items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-semibold shadow-md ${
                placeLabelBelow ? "top-full mt-0.5" : "-top-5"
              } ${style.badge}`}
            >
              <span className="shrink-0 font-code">
                {mark.author === "ai" ? `AI ${badgeNum}` : `나 ${badgeNum}`}
              </span>
              <span className="truncate">{mark.label}</span>
            </div>

            {/* Focused Mark Floating Action Bar & AI Rationale Callout */}
            {isFocused && (
              <div
                onClick={(ev) => ev.stopPropagation()}
                className={`absolute right-0 z-30 flex flex-col items-end gap-1 ${
                  topPct > 75 ? "bottom-full mb-1" : "top-full mt-1"
                }`}
              >
                {mark.note && (
                  <div className="max-w-[280px] rounded-md border border-white/15 bg-[#1a1c22]/95 px-2.5 py-1.5 text-[11px] leading-snug text-slate-100 shadow-2xl backdrop-blur">
                    <div className="mb-0.5 font-semibold text-amber-200">{mark.label}</div>
                    <div className="text-slate-200/90">{mark.note}</div>
                  </div>
                )}
                <div className="flex items-center gap-1 rounded-md border border-white/15 bg-[#1e2028]/95 px-1.5 py-1 text-[10.5px] text-slate-200 shadow-xl backdrop-blur">
                  {onAttachMarkToAi && (
                    <button
                      type="button"
                      onClick={() => onAttachMarkToAi(mark.id)}
                      className="flex items-center gap-1 rounded bg-violet-500/85 px-2 py-0.5 font-medium text-white hover:bg-violet-500"
                      title="이 영역(크롭 이미지 + 좌표 + 텍스트)을 AI Composer에 첨부"
                    >
                      <Sparkles className="h-3 w-3" />
                      <span>AI에 질문</span>
                    </button>
                  )}
                  {onCopyMarkCitation && (
                    <button
                      type="button"
                      onClick={() => onCopyMarkCitation(mark.id)}
                      className="flex items-center gap-1 rounded px-1.5 py-0.5 text-slate-300 hover:bg-white/10 hover:text-white"
                      title="<<resource: ...>> 인용 태그 복사"
                    >
                      <Copy className="h-3 w-3" />
                      <span>인용</span>
                    </button>
                  )}
                  {onDeleteMark && (
                    <button
                      type="button"
                      onClick={() => onDeleteMark(mark.id)}
                      className="rounded p-0.5 text-slate-400 hover:bg-rose-500/20 hover:text-rose-300"
                      title="마크 삭제"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  )}
                </div>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
};

/**
 * Multi-page PDF.js viewer with exact page jumping, TextLayer quote highlighting,
 * 0..1000 BBox overlays, interactive drag/click visual pointing, and shared AI/User live markings.
 */
export const PdfDocumentViewer: React.FC<PdfDocumentViewerProps> = ({
  url,
  highlight,
  marks = [],
  focusedMarkId,
  onActivePageChange,
  onUserMarkCreate,
  onSelectMark,
  onDeleteMark,
  onAttachMarkToAi,
  onCopyMarkCitation,
  toolbarExtra,
}) => {
  const [pdfDoc, setPdfDoc] = useState<PdfDocumentProxy | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [zoom, setZoom] = useState<number | "fit">("fit");
  const [viewportWidth, setViewportWidth] = useState<number>(0);
  const [activePage, setActivePage] = useState(1);
  const [pointingEnabled, setPointingEnabled] = useState(true);
  const viewportRef = useRef<HTMLDivElement>(null);
  const pageRefs = useRef<Map<number, HTMLDivElement>>(new Map());

  const numPages = pdfDoc?.numPages ?? 0;

  useEffect(() => {
    if (numPages > 0) {
      onActivePageChange?.(activePage, numPages);
    }
  }, [activePage, numPages, onActivePageChange]);

  // Measure actual scroll container inner width (`clientWidth` excludes vertical scrollbar)
  useEffect(() => {
    const el = viewportRef.current;
    if (!el) return;
    const measure = () => {
      const next = Math.floor(el.clientWidth);
      if (next <= 0) return;
      setViewportWidth((prev) => (Math.abs(next - prev) >= 4 ? next : prev));
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // Track visible page on scroll via IntersectionObserver
  useEffect(() => {
    const root = viewportRef.current;
    if (!root || !pdfDoc || typeof IntersectionObserver === "undefined") return;
    const ratios = new Map<number, number>();
    const io = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const p = Number((entry.target as HTMLElement).dataset.pdfPage);
          if (Number.isFinite(p) && p >= 1) {
            ratios.set(p, entry.isIntersecting ? entry.intersectionRatio : 0);
          }
        }
        let bestPage = 0;
        let bestRatio = 0;
        for (const [p, r] of ratios.entries()) {
          if (r > bestRatio) {
            bestRatio = r;
            bestPage = p;
          }
        }
        if (bestPage > 0) setActivePage(bestPage);
      },
      { root, threshold: [0.1, 0.35, 0.6, 0.85] }
    );
    for (const el of pageRefs.current.values()) io.observe(el);
    return () => io.disconnect();
  }, [pdfDoc, numPages]);

  // Scoped Ctrl/Cmd + Mouse Wheel (and trackpad pinch) zoom on the PDF viewport
  useEffect(() => {
    const el = viewportRef.current;
    if (!el) return;
    const onWheel = (ev: WheelEvent) => {
      if (!ev.ctrlKey && !ev.metaKey) return;
      ev.preventDefault();
      ev.stopPropagation();
      const absY = Math.abs(ev.deltaY);
      const step = absY < 40 ? Math.max(2, Math.round(absY * 0.4)) : 10;
      const delta = ev.deltaY < 0 ? step : -step;
      setZoom((prev) => {
        const cur = prev === "fit" ? 100 : prev;
        return Math.max(40, Math.min(250, cur + delta));
      });
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, []);

  const registerRef = useCallback((pageNum: number, el: HTMLDivElement | null) => {
    if (el) pageRefs.current.set(pageNum, el);
    else pageRefs.current.delete(pageNum);
  }, []);

  useEffect(() => {
    let cancelled = false;
    setPdfDoc(null);
    setError(null);
    getCachedPdfDocument(url)
      .then((doc) => {
        if (!cancelled) setPdfDoc(doc);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : String(err ?? "PDF 로드 실패"));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [url]);

  const scrollToPage = useCallback((pageNum: number) => {
    setActivePage(pageNum);
    window.setTimeout(() => {
      const el = pageRefs.current.get(pageNum);
      el?.scrollIntoView({ block: "start", behavior: "smooth" });
    }, 60);
  }, []);

  // Auto-scroll when a live AI/User mark is focused
  useEffect(() => {
    if (!pdfDoc || !focusedMarkId) return;
    const target = marks.find((m) => m.id === focusedMarkId);
    if (target?.page && target.page >= 1) {
      scrollToPage(Math.min(pdfDoc.numPages, target.page));
    }
  }, [pdfDoc, focusedMarkId, marks, scrollToPage]);

  useEffect(() => {
    if (!pdfDoc || !highlight) return;
    if (highlight.page && highlight.page >= 1) {
      const safe = Math.min(pdfDoc.numPages, highlight.page);
      scrollToPage(safe);
      return;
    }
    if (highlight.quoteText?.trim()) {
      const needle = highlight.quoteText.trim().toLowerCase();
      let cancelled = false;
      void (async () => {
        for (let p = 1; p <= pdfDoc.numPages; p += 1) {
          const page = await pdfDoc.getPage(p);
          const content = await page.getTextContent();
          const joined = (content.items as TextItemLike[])
            .map((i) => i.str ?? "")
            .join(" ")
            .toLowerCase();
          if (joined.includes(needle)) {
            if (!cancelled) scrollToPage(p);
            return;
          }
        }
      })();
      return () => {
        cancelled = true;
      };
    }
  }, [pdfDoc, highlight, scrollToPage]);

  const marksByPage = useMemo(() => {
    const map = new Map<number, PdfAnnotationMark[]>();
    for (const m of marks) {
      const p = m.page && m.page >= 1 ? m.page : activePage;
      const list = map.get(p) ?? [];
      list.push(m);
      map.set(p, list);
    }
    return map;
  }, [marks, activePage]);

  const fitWidth = viewportWidth > 0 ? Math.max(220, viewportWidth - 40) : 520;
  const renderWidth = zoom === "fit" ? fitWidth : Math.max(200, Math.round(fitWidth * (zoom / 100)));
  const targetHighlightPage = highlight
    ? Math.max(1, Math.min(numPages || 1, highlight.page ?? activePage))
    : null;

  return (
    <div className="flex h-full w-full flex-col overflow-hidden bg-[#141518]">
      {/* Mini page jump, visual pointing toggle & zoom control bar */}
      <div className="flex h-8 shrink-0 items-center justify-between border-b border-white/10 bg-[#202226] px-3 text-[11px] text-slate-300">
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={!pdfDoc || activePage <= 1}
            onClick={() => scrollToPage(Math.max(1, activePage - 1))}
            className="rounded p-1 hover:bg-white/10 disabled:opacity-35"
            title="이전 페이지"
          >
            <ChevronLeft className="h-3.5 w-3.5" />
          </button>
          <span className="font-code text-[11px]">
            p.{activePage} / {numPages || "…"}
          </span>
          <button
            type="button"
            disabled={!pdfDoc || activePage >= numPages}
            onClick={() => scrollToPage(Math.min(numPages, activePage + 1))}
            className="rounded p-1 hover:bg-white/10 disabled:opacity-35"
            title="다음 페이지"
          >
            <ChevronRight className="h-3.5 w-3.5" />
          </button>
          {highlight && (
            <button
              type="button"
              onClick={() => scrollToPage(targetHighlightPage ?? 1)}
              className="ml-1.5 flex items-center gap-1 rounded border border-amber-400/45 bg-amber-500/15 px-2 py-0.5 text-[10.5px] text-amber-200 hover:bg-amber-500/25"
            >
              <Crosshair className="h-3 w-3" />
              <span>인용 위치로 (p.{targetHighlightPage})</span>
            </button>
          )}
        </div>
        <div className="flex items-center gap-1">
          {toolbarExtra}
          {onUserMarkCreate && (
            <button
              type="button"
              onClick={() => setPointingEnabled((v) => !v)}
              className={`mr-1 flex items-center gap-1 rounded border px-2 py-0.5 text-[10.5px] transition-colors ${
                pointingEnabled
                  ? "border-violet-400/50 bg-violet-500/20 text-violet-200"
                  : "border-white/10 bg-transparent text-slate-400 hover:text-slate-200"
              }`}
              title="PDF 위를 드래그(영역 지정) 또는 클릭(포인트 찍기)해 AI와 함께 분석"
            >
              <MousePointerClick className="h-3 w-3" />
              <span>{pointingEnabled ? "포인팅 ON" : "포인팅 OFF"}</span>
            </button>
          )}
          <button
            type="button"
            onClick={() => setZoom((z) => (z === "fit" ? 85 : Math.max(40, z - 15)))}
            className="rounded p-1 hover:bg-white/10"
            title="축소"
          >
            <ZoomOut className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setZoom("fit")}
            className={`flex items-center gap-1 rounded px-1.5 py-0.5 font-code text-[10.5px] hover:bg-white/10 ${
              zoom === "fit" ? "text-amber-300" : "text-slate-200"
            }`}
            title="가로 폭 맞춤 (Fit)"
          >
            <Maximize className="h-3 w-3" />
            <span>{zoom === "fit" ? "Fit" : `${zoom}%`}</span>
          </button>
          <button
            type="button"
            onClick={() => setZoom((z) => (z === "fit" ? 115 : Math.min(250, z + 15)))}
            className="rounded p-1 hover:bg-white/10"
            title="확대"
          >
            <ZoomIn className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      <div ref={viewportRef} className="min-h-0 flex-1 overflow-auto px-4 py-4">
        {error ? (
          <div className="mx-auto flex max-w-md flex-col items-center gap-2 rounded-lg border border-rose-500/30 bg-rose-500/10 p-6 text-center text-[12px] text-rose-200">
            <AlertCircle className="h-5 w-5 text-rose-400" />
            <div className="font-semibold">PDF 를 불러오지 못했습니다</div>
            <div className="font-code text-[11px] text-rose-300/80">{error}</div>
          </div>
        ) : !pdfDoc ? (
          <div className="flex h-full items-center justify-center gap-2 text-[12px] text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-amber-400" />
            <span>PDF.js 문서 로딩 중...</span>
          </div>
        ) : (
          <div className="flex flex-col gap-5 pb-10">
            {Array.from({ length: numPages }, (_, idx) => idx + 1).map((pageNum) => (
              <PdfSinglePageCanvas
                key={pageNum}
                pdfDoc={pdfDoc}
                pageNumber={pageNum}
                renderWidth={renderWidth}
                highlight={highlight}
                isTargetPage={targetHighlightPage === pageNum}
                pageMarks={marksByPage.get(pageNum) ?? []}
                focusedMarkId={focusedMarkId}
                interactiveMarking={pointingEnabled}
                onUserMarkCreate={onUserMarkCreate}
                onSelectMark={onSelectMark}
                onDeleteMark={onDeleteMark}
                onAttachMarkToAi={onAttachMarkToAi}
                onCopyMarkCitation={onCopyMarkCitation}
                registerRef={registerRef}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  );
};
