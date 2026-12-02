import React, { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, Clock, Loader2 } from "lucide-react";

import {
  DEFAULT_SNAP_THRESHOLD_PX,
  findNearestFlowGap,
  getBlockKind,
  getBlockSlotIds,
  getDefaultBlockFrameHeight,
  getPageContentWidth,
  isBlockLocked,
  isFramedPage,
  resolvePageDimensionsPx,
  resolvePageMargins,
  snapFrame,
  type AlignmentGuideLine,
  type BackdataChunk,
  type FlowGap,
  type InsertableBlockKind,
  type LayoutBlock,
  type SnapRect,
  type TableCommand,
  type VDocPage,
  type VDocSlot,
} from "@vibe/vdoc-schema";
import { formatPageFooterTemplate } from "@vibe/style-core";
import { SlotRichTextEditor, type SlotAiAction } from "@vibe/slot-editor";

import { AlignmentGuides } from "./AlignmentGuides";
import type { DropEdge, QuickAddKind } from "./BlockFrame";
import { InsertCursorButton } from "./InsertCursorButton";
import { InsertMenu } from "./InsertMenu";
import { BaseBlockWrapper } from "./base/BaseBlockWrapper";
import { getBlockView, type BlockRenderContext, type SlotBoxOptions, type TableCellLike } from "./block-views";
import type { TableSelectionInfo } from "./InteractiveTable";
import { CanvasKeyLayerContext, type CanvasKeyRegistrar } from "./keyLayer";
import { ACCENT, BLOCK_DRAG_MIME, DROP_LINE, MEDIA_DRAG_MIME, NEW_BLOCK_DRAG_MIME } from "./tokens";
import { FloatingSlotPopover } from "./FloatingSlotPopover";
import { useVDocStyle } from "./styleContext";

export interface TableSelectionTarget extends TableSelectionInfo {
  pageId: string;
  blockId: string;
  sectionId: string | null;
}

export interface PagePendingState {
  status: "queued" | "running" | "failed" | "cancelled";
  sourcePageNumber: number;
  queuePosition?: number;
  totalInJob?: number;
  stage?: string;
  iter?: number;
  verdict?: string | null;
  spanScore?: number | null;
  message?: string;
  error?: string | null;
  warnings?: string[];
  previewThumb?: string | null;
}

export interface VDocPageSheetProps {
  docTitle?: string;
  totalPages?: number;
  /**
   * 이음매 없는 지면(scroll · 블로그): 쪽 사이 간격 · 그림자 없이 위아래로 붙여 한 단처럼 그린다.
   * 쪽은 여전히 편집 · AI 범위 단위다 (편집 모드에서는 경계에 옅은 점선만).
   */
  seamless?: boolean;
  page: VDocPage;
  slots: Record<string, VDocSlot>;
  backdata: Record<string, BackdataChunk>;
  mode: "Editing" | "Viewing";
  selectedBlockId?: string | null;
  selectedSlotId: string | null;
  composerOpenSlotId: string | null;
  registerKeyLayer?: CanvasKeyRegistrar;
  isExternalRangeActive?: () => boolean;
  onSelectPage: (pageId: string) => void;
  onSelectBlock?: (blockId: string) => void;
  onSelectSlot: (slotId: string) => void;
  onToggleComposerForSlot: (slotId: string) => void;
  onOpenBackdataDrawer: (slotId: string) => void;
  onUpdateSlotContent: (slotId: string, html: string) => void;
  onMoveBlock: (pageId: string, blockIndex: number, direction: -1 | 1) => void;
  onDeleteBlock: (pageId: string, blockId: string) => void;
  onMoveBlockTo?: (fromPageId: string, blockId: string, toPageId: string, toIndex: number) => void;
  onInsertBlock?: (pageId: string, kind: QuickAddKind, index: number) => void;
  /** 리소스 사진을 끌어 놓았다 — 그 자리에 이미지 블록 (`src` 는 `resource:<id>`). */
  onInsertMedia?: (pageId: string, src: string, alt: string, index: number) => void;
  onInsertBlockAtY?: (pageId: string, y: number, kind: InsertableBlockKind | string, flowGaps?: readonly FlowGap[]) => void;
  onCopyBlock?: (pageId: string, blockId: string) => void;
  onDuplicateBlock?: (pageId: string, blockId: string) => void;
  onToggleBlockLock?: (pageId: string, blockId: string) => void;
  /** Framed blocks moved with the ⋮⋮ handle: new frame position in px. */
  onMoveBlockFrame?: (pageId: string, blockId: string, x: number, y: number) => void;
  onResizeBlockFrame?: (pageId: string, blockId: string, dw: number, dh: number) => void;
  onUpdateBlock?: (pageId: string, blockId: string, updater: (prev: LayoutBlock) => LayoutBlock) => void;
  onTableCommand?: (pageId: string, blockId: string, sectionId: string | null, cmd: TableCommand) => void;
  onTableSelectionChange?: (target: TableSelectionTarget | null) => void;
  onSlotAiAction?: (slotId: string, action: SlotAiAction, selectedText: string) => void;
  renderInlineComposer?: (slot: VDocSlot, boundChunks: BackdataChunk[]) => React.ReactNode;
  /**
   * 슬롯 본문을 감싼다 — 승인 대기 변경안이 있으면 diff 를 보이고, 채움 상태 · 강조를 덧칠한다.
   * 고정 참조여야 한다 (상태는 감싸는 컴포넌트가 스스로 구독한다).
   */
  wrapSlotContent?: (slot: VDocSlot, content: React.ReactNode) => React.ReactNode;
  /**
   * 블록 전체를 감싼다 — 블록 단위 에셋 교체/추가 제안(Unified Diff)을 캔버스 위에 직접 띄운다.
   * 고정 참조여야 한다 (상태는 감싸는 컴포넌트가 스스로 구독한다).
   */
  wrapBlockContent?: (block: LayoutBlock, content: React.ReactNode) => React.ReactNode;
  /**
   * 페이지 플로우 블록 목록 맨 아래에 덧붙이는 영역 (기준 블록 없는 새 에셋 블록 삽입 제안 등).
   * 고정 참조여야 한다.
   */
  renderAfterPageBlocks?: (page: VDocPage) => React.ReactNode;
  pendingState?: PagePendingState | null;
  onCancelPendingPage?: (pageId: string) => void;
  onRetryPendingPage?: (pageId: string) => void;
  onRemovePendingPage?: (pageId: string) => void;
}


const readDragPayload = (e: React.DragEvent) => {
  const moved = e.dataTransfer.getData(BLOCK_DRAG_MIME);
  if (moved) return { kind: "move" as const, ...(JSON.parse(moved) as { pageId: string; blockId: string }) };
  const added = e.dataTransfer.getData(NEW_BLOCK_DRAG_MIME);
  if (added) return { kind: "new" as const, blockKind: added as QuickAddKind };
  const media = e.dataTransfer.getData(MEDIA_DRAG_MIME);
  if (media) {
    try {
      const parsed = JSON.parse(media) as { src?: string; alt?: string };
      if (parsed.src) return { kind: "media" as const, src: parsed.src, alt: parsed.alt ?? "" };
    } catch {
      /* 다른 앱이 넣은 깨진 값 — 무시 */
    }
  }
  return null;
};

const blockSlotIdsCache = new WeakMap<LayoutBlock, readonly string[]>();

/** 블록이 담은 슬롯 ID (블록 객체가 같으면 다시 계산하지 않는다). */
function blockSlotIdsOf(block: LayoutBlock): readonly string[] {
  let ids = blockSlotIdsCache.get(block);
  if (!ids) {
    ids = getBlockSlotIds(block);
    blockSlotIdsCache.set(block, ids);
  }
  return ids;
}

interface PageBlockProps {
  block: LayoutBlock;
  bIdx: number;
  /** 이 블록 렌더에 영향을 주는 원시값들 (선택 · 드롭 위치 · 편집 가능 · 블록 수). */
  sig: string;
  /** 이 블록 슬롯들의 객체 — 하나라도 바뀌면 다시 그린다. */
  slotRefs: readonly unknown[];
  /** 인라인 Composer 가 이 블록에 열렸을 때만 백데이터를 본다. */
  backdataRef: unknown;
  render: (block: LayoutBlock, bIdx: number) => React.ReactNode;
}

/**
 * 블록 하나. 슬롯 선택 · 타이핑 반영이 바뀌어도 관계없는 블록(특히 칸이 많은 표)은 다시 그리지 않는다.
 * `render` 는 항상 최신 클로저를 부르는 고정 참조라 비교하지 않는다.
 */
const PageBlock = React.memo(
  function PageBlock({ block, bIdx, render }: PageBlockProps) {
    return <>{render(block, bIdx)}</>;
  },
  (a, b) =>
    a.block === b.block &&
    a.bIdx === b.bIdx &&
    a.sig === b.sig &&
    a.backdataRef === b.backdataRef &&
    a.slotRefs.length === b.slotRefs.length &&
    a.slotRefs.every((ref, i) => ref === b.slotRefs[i])
);

/**
 * `.vdoc` A4 page renderer (`@vibe/slot-canvas`): page sheet, header/footer slots and the
 * LayoutBlock kinds, with yesform/PandaDoc editing affordances on blocks and tables.
 */
export const VDocPageSheet: React.FC<VDocPageSheetProps> = ({
  totalPages,
  seamless = false,
  page,
  slots,
  backdata = {},
  mode,
  selectedBlockId,
  selectedSlotId,
  composerOpenSlotId,
  registerKeyLayer,
  isExternalRangeActive,
  onSelectPage,
  onSelectBlock,
  onSelectSlot,
  onUpdateSlotContent,
  onMoveBlock,
  onDeleteBlock,
  onMoveBlockTo,
  onInsertBlock,
  onInsertMedia,
  onInsertBlockAtY,
  onCopyBlock,
  onDuplicateBlock,
  onToggleBlockLock,
  onMoveBlockFrame,
  onResizeBlockFrame,
  onUpdateBlock,
  onTableCommand,
  onTableSelectionChange,
  onSlotAiAction,
  renderInlineComposer,
  wrapSlotContent,
  wrapBlockContent,
  renderAfterPageBlocks,
  pendingState,
  onCancelPendingPage,
  onRetryPendingPage,
  onRemovePendingPage,
}) => {
  const docStyle = useVDocStyle();
  const editable = mode === "Editing" && !pendingState;
  const layout = page.layout;
  /** Pages with their own typography or active StylePack let slots inherit it instead of Studio defaults. */
  const inheritsTypography = Boolean(layout || docStyle);
  const [dropTarget, setDropTarget] = useState<{ blockId: string; edge: DropEdge } | null>(null);
  const [draggingBlockId, setDraggingBlockId] = useState<string | null>(null);
  const sheetRef = useRef<HTMLDivElement>(null);
  const pageRef = useRef(page);
  pageRef.current = page;
  const [activeGuides, setActiveGuides] = useState<readonly AlignmentGuideLine[]>([]);
  const activeGuideKeyRef = useRef("");
  const [cursorTarget, setCursorTarget] = useState<{ y: number; gaps?: FlowGap[] } | null>(null);
  const [insertMenuState, setInsertMenuState] = useState<{ y: number; gaps?: FlowGap[] } | null>(null);
  const hoveringInsertBtnRef = useRef(false);
  const insertMenuOpenRef = useRef(false);
  insertMenuOpenRef.current = insertMenuState !== null;
  const hideInsertTimerRef = useRef<number | null>(null);

  const cancelHideInsertCursor = useCallback(() => {
    if (hideInsertTimerRef.current !== null) {
      window.clearTimeout(hideInsertTimerRef.current);
      hideInsertTimerRef.current = null;
    }
  }, []);

  const scheduleHideInsertCursor = useCallback(() => {
    cancelHideInsertCursor();
    hideInsertTimerRef.current = window.setTimeout(() => {
      hideInsertTimerRef.current = null;
      if (!hoveringInsertBtnRef.current && !insertMenuOpenRef.current) {
        setCursorTarget(null);
      }
    }, 150);
  }, [cancelHideInsertCursor]);

  useEffect(() => () => cancelHideInsertCursor(), [cancelHideInsertCursor]);

  useEffect(() => {
    const clear = () => {
      setDropTarget(null);
      setDraggingBlockId(null);
    };
    document.addEventListener("dragend", clear);
    document.addEventListener("drop", clear);
    return () => {
      document.removeEventListener("dragend", clear);
      document.removeEventListener("drop", clear);
    };
  }, []);

  const handleDrop = (e: React.DragEvent, toIndex: number) => {
    const payload = readDragPayload(e);
    setDropTarget(null);
    if (!payload) return;
    if (payload.kind === "move") onMoveBlockTo?.(payload.pageId, payload.blockId, page.pageId, toIndex);
    else if (payload.kind === "media") onInsertMedia?.(page.pageId, payload.src, payload.alt, toIndex);
    else onInsertBlock?.(page.pageId, payload.blockKind, toIndex);
  };

  const blockDragProps = (block: LayoutBlock) => ({
    draggable: editable,
    onDragStart: (e: React.DragEvent) => {
      e.stopPropagation();
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData(BLOCK_DRAG_MIME, JSON.stringify({ pageId: page.pageId, blockId: block.blockId }));
      setDraggingBlockId(block.blockId);
    },
    onDragEnd: () => {
      setDraggingBlockId(null);
      setDropTarget(null);
    },
  });

  const renderSlotBox = (slotId: string, opts: SlotBoxOptions = {}) => {
    const { variant = "inline", className = "", darkTheme = false, compact = false, style = {} } = opts;
    const slot = slots[slotId];
    if (!slot) return null;
    const isSelected = selectedSlotId === slotId;
    const isComposerOpen = composerOpenSlotId === slotId;
    const isLocked = !editable || Boolean(slot.constraints?.locked);
    const slotChunks = (Array.isArray(slot.backDataRefs) ? slot.backDataRefs : [])
      .map((cid) => backdata[cid])
      .filter(Boolean);

    const alignClass =
      slot.constraints?.align === "right" ? "text-right" : slot.constraints?.align === "center" ? "text-center" : "";
    const toneClass = slot.constraints?.tone ? `vdoc-slot-${slot.constraints.tone}` : "";

    const slotStyle: React.CSSProperties = {
      fontSize: slot.constraints?.fontSize,
      lineHeight: slot.constraints?.lineHeight,
      fontWeight: slot.constraints?.fontWeight,
      color: slot.constraints?.color,
      letterSpacing: slot.constraints?.letterSpacing,
      textAlign: slot.constraints?.align,
      ...style,
    };

    // Inline slots show a square focus ring hugging the text; cell slots leave focus to the cell.
    const focusClass =
      variant === "inline" && editable && isSelected ? "outline outline-1 outline-offset-[3px]" : "";

    return (
      <div
        key={slotId}
        data-slot-id={slotId}
        data-vdoc-unit={slotId}
        data-unit-kind="slot"
        onClick={(e) => {
          e.stopPropagation();
          onSelectSlot(slotId);
        }}
        className={`relative min-w-0 ${focusClass} ${toneClass} ${alignClass} ${className}`}
        style={focusClass ? { outlineColor: `${ACCENT}80` } : undefined}
      >
        <div
          style={slotStyle}
          className={`min-w-0 break-words ${
            inheritsTypography || slot.constraints?.fontSize || /(^|\s)text-(\[|xs|sm|base|lg|xl|2xl|3xl)/.test(className)
              ? ""
              : compact
                ? "text-[12.5px] leading-snug"
                : "text-sm"
          } ${darkTheme ? "text-white" : inheritsTypography ? "" : "text-slate-900"}`}
        >
          {(() => {
            const content =
              slot.constraints?.tone === "brand-logo" || Boolean(slot.content && slot.content.includes("<img")) ? (
                <div className="py-1 select-none flex items-center justify-center w-full" dangerouslySetInnerHTML={{ __html: slot.content }} />
              ) : (
                <SlotRichTextEditor
                  slotId={slotId}
                  content={slot.content}
                  readOnly={isLocked}
                  placeholder={slot.constraints?.placeholder}
                  onSelectSlot={onSelectSlot}
                  onChangeContent={onUpdateSlotContent}
                  onAiAction={onSlotAiAction}
                />
              );
            return wrapSlotContent ? wrapSlotContent(slot, content) : content;
          })()}
        </div>

        {isComposerOpen && editable && renderInlineComposer && (
          // 피그마 프롬프트 팝오버처럼 슬롯 아래에 떠 있는다 (아래 내용을 밀어내지 않는다).
          <FloatingSlotPopover>{renderInlineComposer(slot, slotChunks)}</FloatingSlotPopover>
        )}
      </div>
    );
  };

  const renderNestedBlocks = (nestedBlocks: readonly LayoutBlock[]) => (
    <div className="flex w-full flex-col gap-2 text-left">
      {nestedBlocks.map((nested) => {
        const model = getBlockKind(nested.kind);
        return (
          <div
            key={nested.blockId}
            data-nested-block-id={nested.blockId}
            className="min-w-0 w-full"
            onClick={(e) => {
              if (!editable) return;
              e.stopPropagation();
              onSelectBlock?.(nested.blockId);
            }}
          >
            <BaseBlockWrapper
              block={nested}
              editable={editable}
              selected={selectedBlockId === nested.blockId}
              editing={Boolean(
                selectedSlotId &&
                  activeBlockId === nested.blockId &&
                  selectedBlockId !== nested.blockId
              )}
              resizable={Boolean(model.layout?.resizable)}
              hasOwnGrip={Boolean(model.layout?.ownGrip)}
              locked={isBlockLocked(nested, slots)}
              onSelectBlock={(id) => onSelectBlock?.(id)}
              dropEdge={null}
              canMoveUp={false}
              canMoveDown={false}
              onMoveUp={() => {}}
              onMoveDown={() => {}}
              onCopy={onCopyBlock ? () => onCopyBlock(page.pageId, nested.blockId) : undefined}
              onToggleLock={() => onToggleBlockLock?.(page.pageId, nested.blockId)}
              onDelete={() => onDeleteBlock(page.pageId, nested.blockId)}
            >
              {renderBlockBody(nested)}
            </BaseBlockWrapper>
          </div>
        );
      })}
    </div>
  );

  const cellSlot = (cell: TableCellLike, hAlignClass: string) => {
    if (cell.blocks && cell.blocks.length > 0) {
      return (
        <div
          className={`w-full ${hAlignClass}`}
          style={{
            fontSize: cell.fontSize,
            lineHeight: cell.lineHeight,
            color: cell.color,
            fontWeight: cell.fontWeight,
            fontFamily: cell.fontFamily,
          }}
        >
          {renderNestedBlocks(cell.blocks)}
        </div>
      );
    }
    return renderSlotBox(cell.slotId, {
      variant: "cell",
      className: hAlignClass,
      compact: Boolean(cell.compact || cell.padding),
      style: {
        fontSize: cell.fontSize,
        lineHeight: cell.lineHeight,
        color: cell.color,
        fontWeight: cell.fontWeight,
        fontFamily: cell.fontFamily,
        textAlign: cell.hAlign as React.CSSProperties["textAlign"],
        whiteSpace: cell.whiteSpace as React.CSSProperties["whiteSpace"],
        fontVariantNumeric: cell.fontVariantNumeric as React.CSSProperties["fontVariantNumeric"],
        paddingLeft: cell.listIndent,
        textIndent: cell.hangingIndent,
      },
    });
  };

  /** 블록 뷰에 넘기는 공통 연결 — 뷰는 이것만 보고 몸통을 그린다 (`block-views`). */
  const renderContext = (block: LayoutBlock): BlockRenderContext => ({
    page,
    slots,
    editable,
    selectedBlockId: selectedBlockId ?? null,
    selectedSlotId,
    renderSlot: renderSlotBox,
    renderNestedBlocks,
    renderSummary,
    tableBindings: (sectionId) => ({
      editable,
      selectedSlotId,
      blockSelected: selectedBlockId === block.blockId,
      onSelectBlock: () => onSelectBlock?.(block.blockId),
      isExternalRangeActive,
      onSelectSlot,
      onCommand: (cmd) => onTableCommand?.(page.pageId, block.blockId, sectionId, cmd),
      onDeleteTable: () => onDeleteBlock(page.pageId, block.blockId),
      onSelectionChange: (info) =>
        onTableSelectionChange?.(info ? { ...info, pageId: page.pageId, blockId: block.blockId, sectionId } : null),
      gripDragProps: block.frame ? undefined : blockDragProps(block),
      renderCell: (cell, { hAlignClass }) => cellSlot(cell, hAlignClass),
    }),
    updateBlock: (updater) => onUpdateBlock?.(page.pageId, block.blockId, updater),
    unitAttrs: (unitId, kind) => ({ "data-vdoc-unit": unitId, "data-unit-kind": kind }),
  });

  const renderBlockBody = (block: LayoutBlock) => {
    const { View } = getBlockView(block.kind);
    return <View block={block} ctx={renderContext(block)} />;
  };

  function renderSummary(
    summary: {
      align?: "left" | "center" | "right";
      width?: string;
      items: Extract<LayoutBlock, { kind: "summary-list" }>["items"];
    },
    spacing: string
  ) {
    return (
      <div
        className={`flex flex-col ${
          summary.align === "left" ? "items-start" : summary.align === "center" ? "items-center" : "items-end"
        } w-full ${spacing} pr-1`}
      >
        <div style={{ width: summary.width || "320px" }} className="space-y-1.5">
          {summary.items.map((item) => (
            <div
              key={item.itemId}
              style={{
                borderTop: item.borderTop,
                paddingTop: item.borderTop ? "8px" : "2px",
                paddingBottom: "2px",
                color: item.textColor || (item.isTotal ? "#0f172a" : "#475569"),
                fontSize: item.fontSize || (item.isTotal ? "14.5px" : "13px"),
                fontWeight: item.fontWeight || (item.isTotal ? "700" : "500"),
              }}
              className="flex items-center justify-between"
            >
              {item.labelSlotId ? renderSlotBox(item.labelSlotId, { className: "text-left" }) : <span>{item.label}</span>}
              {item.valueSlotId ? (
                renderSlotBox(item.valueSlotId, { className: "text-right" })
              ) : (
                <span className={item.isTotal ? "font-bold text-slate-900" : "font-medium"}>{item.value}</span>
              )}
            </div>
          ))}
        </div>
      </div>
    );
  }

  const basePageDims = resolvePageDimensionsPx(page);
  const pageDims = {
    width: page.pageRect?.width ?? docStyle?.pageGrid.width ?? basePageDims.width,
    height: basePageDims.height,
  };
  const effectiveMargin = layout?.margin ?? docStyle?.pageGrid.margins;
  const contentPadding = effectiveMargin ? "" : page.hideHeaderFooter ? "px-14 pt-12 pb-12" : "px-10 py-6";
  const contentStyle: React.CSSProperties = {
    display: "flex",
    flexDirection: "column",
    gap: layout?.blockGap ?? docStyle?.pageGrid.blockGap ?? (page.hideHeaderFooter ? 20 : 24),
    ...(effectiveMargin
      ? {
          paddingTop: effectiveMargin.top,
          paddingRight: effectiveMargin.right,
          paddingBottom: effectiveMargin.bottom,
          paddingLeft: effectiveMargin.left,
        }
      : {}),
  };
  const sheetStyle: React.CSSProperties = {
    width: pageDims.width,
    minWidth: pageDims.width,
    maxWidth: pageDims.width,
    minHeight: seamless ? undefined : pageDims.height,
    backgroundColor: layout?.background ?? docStyle?.pageGrid.background ?? undefined,
    fontFamily: layout?.fontFamily ?? docStyle?.bodyText.fontFamily,
    fontSize: layout?.fontSize ?? docStyle?.bodyText.fontSize,
    color: layout?.color ?? docStyle?.bodyText.color,
    lineHeight: layout?.lineHeight ?? docStyle?.bodyText.lineHeight,
    ...(layout?.exactText ? { fontKerning: "none", fontVariantLigatures: "none" } : {}),
  };
  const flowIndexes = page.blocks.map((b, i) => (b.frame ? -1 : i)).filter((i) => i >= 0);

  // 포커스된 활성 블록 계산 (직접 선택된 블록 우선, 슬롯 편집 중인 경우 해당 슬롯 소유 블록)
  const activeBlockId = React.useMemo(() => {
    if (selectedBlockId) return selectedBlockId;
    if (selectedSlotId) {
      const owner = page.blocks.find((b) => getBlockSlotIds(b).includes(selectedSlotId));
      if (owner) return owner.blockId;
    }
    return null;
  }, [selectedBlockId, selectedSlotId, page.blocks]);

  const snapBlockMove = useCallback((movingBlock: LayoutBlock, dx: number, dy: number, altKey: boolean) => {
    if (!movingBlock.frame) return { dx, dy };
    const currentPage = pageRef.current;
    const currentDims = resolvePageDimensionsPx(currentPage);
    const sheetEl = sheetRef.current;
    const scale = sheetEl ? sheetEl.getBoundingClientRect().width / currentDims.width || 1 : 1;
    const measureHeight = (id: string, kind: string) => {
      const el = sheetEl?.querySelector<HTMLElement>(`[data-block-id="${CSS.escape(id)}"]`);
      if (el) return el.getBoundingClientRect().height / scale;
      return getDefaultBlockFrameHeight(kind);
    };
    const movingRect: SnapRect = {
      x: movingBlock.frame.x + dx,
      y: movingBlock.frame.y + dy,
      w: movingBlock.frame.w,
      h: movingBlock.frame.h ?? measureHeight(movingBlock.blockId, movingBlock.kind),
    };
    const others: SnapRect[] = [];
    for (const b of currentPage.blocks) {
      if (!b.frame || b.blockId === movingBlock.blockId) continue;
      others.push({
        x: b.frame.x,
        y: b.frame.y,
        w: b.frame.w,
        h: b.frame.h ?? measureHeight(b.blockId, b.kind),
      });
    }
    const pageBox = {
      width: currentDims.width,
      height: currentDims.height,
      margin: resolvePageMargins(currentPage),
    };
    const snapped = snapFrame(movingRect, others, pageBox, DEFAULT_SNAP_THRESHOLD_PX, altKey);
    const guideKey = snapped.guides.map((g) => `${g.axis}:${g.pos}:${g.start}:${g.end}`).join("|");
    if (guideKey !== activeGuideKeyRef.current) {
      activeGuideKeyRef.current = guideKey;
      setActiveGuides(snapped.guides);
    }
    return { dx: snapped.x - movingBlock.frame.x, dy: snapped.y - movingBlock.frame.y };
  }, []);

  const endSnapMove = useCallback(() => {
    if (activeGuideKeyRef.current) {
      activeGuideKeyRef.current = "";
      setActiveGuides([]);
    }
  }, []);

  const collectFlowGaps = useCallback((): FlowGap[] => {
    const sheetEl = sheetRef.current;
    const currentPage = pageRef.current;
    const currentDims = resolvePageDimensionsPx(currentPage);
    const margins = resolvePageMargins(currentPage);
    if (!sheetEl) return [{ index: 0, y: margins.top + 16 }];
    const sheetRect = sheetEl.getBoundingClientRect();
    const scale = sheetRect.width / currentDims.width || 1;
    const gapPx = currentPage.layout?.blockGap ?? (currentPage.hideHeaderFooter ? 20 : 24);
    const flowEls = [...sheetEl.querySelectorAll<HTMLElement>("[data-flow-block-index]")];
    if (flowEls.length === 0) return [{ index: 0, y: margins.top + 16 }];

    const boxes = flowEls.map((el) => {
      const r = el.getBoundingClientRect();
      return {
        index: Number(el.dataset.flowBlockIndex ?? 0),
        top: (r.top - sheetRect.top) / scale,
        bottom: (r.bottom - sheetRect.top) / scale,
      };
    });
    const gaps: FlowGap[] = [];
    gaps.push({
      index: boxes[0].index,
      y: Math.max(Math.max(8, margins.top - 12), Math.round(boxes[0].top - gapPx / 2)),
    });
    for (let i = 0; i < boxes.length - 1; i++) {
      gaps.push({
        index: boxes[i + 1].index,
        y: Math.round((boxes[i].bottom + boxes[i + 1].top) / 2),
      });
    }
    // 마지막 틈(페이지 끝)은 실제로 그려진 시트 높이로 막는다. 내용이 A4 높이를 넘으면 시트가 늘어나는데,
    // 예전처럼 정해진 페이지 높이로 막으면 마지막 틈이 넘친 블록 한가운데(글줄 사이)에 그어졌다.
    const sheetHeight = Math.max(currentDims.height, sheetRect.height / scale);
    gaps.push({
      index: currentPage.blocks.length,
      y: Math.min(sheetHeight - 16, Math.round(boxes[boxes.length - 1].bottom + gapPx / 2)),
    });
    return gaps;
  }, []);

  const pageFramed = isFramedPage(page);
  const pageMargins = resolvePageMargins(page);
  const pageContentWidth = getPageContentWidth(page);

  const renderFramedOrFlowBlock = (block: LayoutBlock, bIdx: number) => {
    const model = getBlockKind(block.kind);
    const frame = block.frame;
    const inner = (
      <BaseBlockWrapper
        block={block}
        editable={editable}
        selected={selectedBlockId === block.blockId}
        editing={Boolean(selectedSlotId && activeBlockId === block.blockId && selectedBlockId !== block.blockId)}
        resizable={Boolean(model.layout?.resizable) || Boolean(frame)}
        hasOwnGrip={Boolean(model.layout?.ownGrip) && !frame}
        locked={isBlockLocked(block, slots)}
        onSelectBlock={onSelectBlock}
        dropEdge={!frame && dropTarget?.blockId === block.blockId ? dropTarget.edge : null}
        dragHandleProps={blockDragProps(block)}
        canMoveUp={bIdx > 0}
        canMoveDown={bIdx < page.blocks.length - 1}
        onDragOverEdge={(edge) => {
          if (frame) return;
          if (dropTarget?.blockId !== block.blockId || dropTarget.edge !== edge) setDropTarget({ blockId: block.blockId, edge });
        }}
        onDropEdge={(e, edge) => !frame && handleDrop(e, edge === "before" ? bIdx : bIdx + 1)}
        onMoveUp={() => onMoveBlock(page.pageId, bIdx, -1)}
        onMoveDown={() => onMoveBlock(page.pageId, bIdx, 1)}
        onCopy={onCopyBlock ? () => onCopyBlock(page.pageId, block.blockId) : undefined}
        onDuplicate={() => onDuplicateBlock?.(page.pageId, block.blockId)}
        onToggleLock={() => onToggleBlockLock?.(page.pageId, block.blockId)}
        onDelete={() => onDeleteBlock(page.pageId, block.blockId)}
        onFreeMove={frame ? (dx, dy) => onMoveBlockFrame?.(page.pageId, block.blockId, frame.x + dx, frame.y + dy) : undefined}
        onSnapMove={frame ? (dx, dy, altKey) => snapBlockMove(block, dx, dy, altKey) : undefined}
        onEndSnapMove={frame ? endSnapMove : undefined}
        onResizeFrame={(dw, dh) => onResizeBlockFrame?.(page.pageId, block.blockId, dw, dh)}
      >
        {renderBlockBody(block)}
      </BaseBlockWrapper>
    );
    return wrapBlockContent ? wrapBlockContent(block, inner) : inner;
  };

  const renderRef = useRef(renderFramedOrFlowBlock);
  renderRef.current = renderFramedOrFlowBlock;
  const renderBlock = useCallback((block: LayoutBlock, bIdx: number) => renderRef.current(block, bIdx), []);

  const containsBlockId = (blk: LayoutBlock, targetId: string | null | undefined): boolean => {
    if (!targetId) return false;
    if (blk.blockId === targetId) return true;
    if (blk.kind === "structured-table") {
      return blk.rows.some((r) =>
        r.cells.some((c) => Boolean(c.blocks?.some((nb) => containsBlockId(nb, targetId))))
      );
    }
    if (blk.kind === "columns-grid" && blk.columns) {
      return blk.columns.some((col) =>
        Boolean(col.blocks?.some((nb) => containsBlockId(nb, targetId)))
      );
    }
    return false;
  };

  /** 블록에 관계있는 선택만 남긴 렌더 입력. */
  const pageBlock = (block: LayoutBlock, bIdx: number) => {
    const ids = blockSlotIdsOf(block);
    const inBlock = (id: string | null | undefined) => (id && ids.includes(id) ? id : "");
    const composerHere = inBlock(composerOpenSlotId);
    const selectedInside = containsBlockId(block, selectedBlockId) ? (selectedBlockId ?? "") : "";
    const sig = [
      editable ? 1 : 0,
      inBlock(selectedSlotId),
      composerHere,
      selectedInside,
      dropTarget?.blockId === block.blockId ? dropTarget.edge : "",
      page.blocks.length,
      docStyle ? `${docStyle.resolvedPack.packId}:${docStyle.resolvedPack.mode}:${docStyle.pack.updatedAt ?? ""}` : "",
    ].join("");
    return (
      <PageBlock
        block={block}
        bIdx={bIdx}
        sig={sig}
        slotRefs={ids.map((id) => slots[id])}
        backdataRef={composerHere ? backdata : null}
        render={renderBlock}
      />
    );
  };

  return (
    <CanvasKeyLayerContext.Provider value={registerKeyLayer ?? null}>
      <section
        id={`vdoc-page-${page.pageId}`}
        onClick={() => onSelectPage(page.pageId)}
        className="mx-auto"
        style={{ width: pageDims.width, minWidth: pageDims.width }}
      >
      {/* Page sheet (A4 default 794 × 1123 px, or explicit pageRect). The ring does not take layout space, so frames map 1:1. */}
      <div
        ref={sheetRef}
        onPointerMove={(e) => {
          if (!editable || draggingBlockId || insertMenuState !== null) return;
          if (hoveringInsertBtnRef.current) return;
          if (typeof document !== "undefined" && document.body.classList.contains("vdoc-range-dragging")) return;
          cancelHideInsertCursor();
          const sheetEl = sheetRef.current;
          if (!sheetEl) return;
          const rect = sheetEl.getBoundingClientRect();
          const scale = rect.width / pageDims.width || 1;
          const rawY = Math.round((e.clientY - rect.top) / scale);
          if (rawY < 0 || rawY > rect.height / scale) return;
          if (pageFramed) {
            const clampedY = Math.max(pageMargins.top, Math.min(pageDims.height - Math.max(24, pageMargins.bottom), rawY));
            setCursorTarget((prev) => (prev && Math.abs(prev.y - clampedY) < 1 ? prev : { y: clampedY }));
          } else {
            const gaps = collectFlowGaps();
            const nearest = findNearestFlowGap(gaps, rawY);
            if (nearest) {
              setCursorTarget((prev) => (prev && prev.y === nearest.y ? prev : { y: nearest.y, gaps }));
            }
          }
        }}
        onPointerLeave={() => {
          scheduleHideInsertCursor();
        }}
        className={
          seamless
            ? `relative bg-white mx-auto flex flex-col justify-between ${editable ? "border-b border-dashed border-slate-200" : ""}`
            : "relative bg-white rounded-xs shadow-[0_4px_28px_rgba(15,23,42,0.08),0_1px_4px_rgba(15,23,42,0.04)] ring-1 ring-slate-900/5 mx-auto flex flex-col justify-between"
        }
        style={sheetStyle}
        data-exact-layout={layout?.exactText ? "" : undefined}
      >
        <AlignmentGuides guides={activeGuides} />

        {editable && (cursorTarget || insertMenuState) && !draggingBlockId && (
          <>
            {!pageFramed && (
              <div
                data-testid="vdoc-insert-flow-line"
                className="pointer-events-none absolute z-[35] h-[2px]"
                style={{
                  left: pageMargins.left,
                  width: pageContentWidth,
                  top: (insertMenuState ?? cursorTarget)!.y,
                  backgroundColor: DROP_LINE,
                }}
              />
            )}
            <InsertCursorButton
              y={(insertMenuState ?? cursorTarget)!.y}
              menuOpen={insertMenuState !== null}
              onHoverChange={(hovering) => {
                hoveringInsertBtnRef.current = hovering;
                if (hovering) {
                  cancelHideInsertCursor();
                } else if (!insertMenuOpenRef.current && !sheetRef.current?.matches(":hover")) {
                  scheduleHideInsertCursor();
                }
              }}
              onToggleMenu={() => {
                if (insertMenuState) {
                  setInsertMenuState(null);
                  return;
                }
                const target = cursorTarget ?? { y: pageMargins.top + 16, gaps: pageFramed ? undefined : collectFlowGaps() };
                setInsertMenuState({ y: target.y, gaps: target.gaps });
              }}
            />
            {insertMenuState && (
              <InsertMenu
                y={insertMenuState.y}
                onSelect={(kind) => {
                  if (onInsertBlockAtY) {
                    onInsertBlockAtY(page.pageId, insertMenuState.y, kind, insertMenuState.gaps);
                  } else if (onInsertBlock) {
                    const nearest = insertMenuState.gaps ? findNearestFlowGap(insertMenuState.gaps, insertMenuState.y) : null;
                    onInsertBlock(page.pageId, kind as QuickAddKind, nearest ? nearest.index : page.blocks.length);
                  }
                }}
                onClose={() => {
                  setInsertMenuState(null);
                  hoveringInsertBtnRef.current = false;
                }}
              />
            )}
          </>
        )}

        {!page.hideHeaderFooter && (
          <div className="group/hf px-10 pt-6 pb-3 border-b border-transparent hover:border-dashed hover:border-slate-200">
            {renderSlotBox(page.headerSlotId, { className: "text-xs text-slate-500" })}
          </div>
        )}

        <div
          className={`${contentPadding} flex-1`}
          style={contentStyle}
          onDragOver={(e) => {
            if (!editable) return;
            e.preventDefault();
            // Below the last flowing block: drop at the end of the page.
            const lastIdx = flowIndexes[flowIndexes.length - 1];
            const last = lastIdx !== undefined ? page.blocks[lastIdx] : undefined;
            if (last && dropTarget?.blockId !== last.blockId) setDropTarget({ blockId: last.blockId, edge: "after" });
          }}
          onDrop={(e) => {
            if (!editable) return;
            e.preventDefault();
            handleDrop(e, page.blocks.length);
          }}
        >
          {page.blocks.length === 0 && editable && (
            <div className="h-24 rounded border border-dashed flex items-center justify-center text-xs text-slate-400" style={{ borderColor: DROP_LINE }}>
              블록을 여기에 끌어다 놓으세요
            </div>
          )}
          {flowIndexes.map((bIdx) => {
            const block = page.blocks[bIdx];
            const isCurrentBlockActive = editable && activeBlockId === block.blockId;
            return (
              <div
                key={block.blockId}
                data-flow-block-index={bIdx}
                style={block.spaceBefore !== undefined ? { marginTop: block.spaceBefore } : undefined}
                className={`transition-all duration-200 ease-out ${
                  isCurrentBlockActive ? "my-4 relative z-20" : "my-0"
                } ${draggingBlockId === block.blockId ? "opacity-40" : "opacity-100"}`}
              >
                {pageBlock(block, bIdx)}
              </div>
            );
          })}
          {renderAfterPageBlocks?.(page)}
        </div>

        {/* Fixed-position blocks, placed by their frame in sheet coordinates. */}
        {page.blocks.map((block, bIdx) => {
          if (!block.frame) return null;
          const isCurrentBlockActive = editable && activeBlockId === block.blockId;
          return (
            <div
              key={block.blockId}
              data-block-id={block.blockId}
              className={`absolute transition-opacity duration-200 ease-out ${
                isCurrentBlockActive ? "z-20" : "z-10"
              }`}
              style={{ left: block.frame.x, top: block.frame.y, width: block.frame.w, height: block.frame.h }}
            >
              {pageBlock(block, bIdx)}
            </div>
          );
        })}

        <AlignmentGuides guides={activeGuides} />

        {editable && (cursorTarget || insertMenuState) && !draggingBlockId && (
          <>
            {!pageFramed && (
              <div
                data-testid="vdoc-insert-flow-line"
                className="pointer-events-none absolute z-[35] h-[2px]"
                style={{
                  left: pageMargins.left,
                  width: pageContentWidth,
                  top: (insertMenuState ?? cursorTarget)!.y,
                  backgroundColor: DROP_LINE,
                }}
              />
            )}
            <InsertCursorButton
              y={(insertMenuState ?? cursorTarget)!.y}
              menuOpen={insertMenuState !== null}
              onHoverChange={(hovering) => {
                hoveringInsertBtnRef.current = hovering;
                if (hovering) {
                  cancelHideInsertCursor();
                } else if (!insertMenuOpenRef.current && !sheetRef.current?.matches(":hover")) {
                  scheduleHideInsertCursor();
                }
              }}
              onToggleMenu={() => {
                if (insertMenuState) {
                  setInsertMenuState(null);
                  return;
                }
                const target = cursorTarget ?? { y: pageMargins.top + 16, gaps: pageFramed ? undefined : collectFlowGaps() };
                setInsertMenuState({ y: target.y, gaps: target.gaps });
              }}
            />
            {insertMenuState && (
              <InsertMenu
                y={insertMenuState.y}
                onSelect={(kind) => {
                  if (onInsertBlockAtY) {
                    onInsertBlockAtY(page.pageId, insertMenuState.y, kind, insertMenuState.gaps);
                  } else if (onInsertBlock) {
                    const nearest = insertMenuState.gaps ? findNearestFlowGap(insertMenuState.gaps, insertMenuState.y) : null;
                    onInsertBlock(page.pageId, kind as QuickAddKind, nearest ? nearest.index : page.blocks.length);
                  }
                }}
                onClose={() => {
                  setInsertMenuState(null);
                  hoveringInsertBtnRef.current = false;
                }}
              />
            )}
          </>
        )}

        {!page.hideHeaderFooter && (
          <div className="px-10 py-3 border-t border-transparent hover:border-dashed hover:border-slate-200">
            {(() => {
              const footerSlot = page.footerSlotId ? slots[page.footerSlotId] : undefined;
              const hasFooterText = Boolean(
                footerSlot?.content && footerSlot.content.replace(/<[^>]*>/g, "").trim().length > 0
              );
              if (hasFooterText || !docStyle?.pageGrid.footerTemplate) {
                return renderSlotBox(page.footerSlotId, { className: "text-xs text-slate-500" });
              }
              const formatted = formatPageFooterTemplate(
                docStyle.pageGrid.footerTemplate,
                page.pageNumber,
                totalPages
              );
              const alignClass =
                docStyle.pageGrid.footerAlign === "left"
                  ? "text-left"
                  : docStyle.pageGrid.footerAlign === "right"
                    ? "text-right"
                    : "text-center";
              return (
                <div data-page-footer-template="" className={`text-xs text-slate-600 select-none ${alignClass}`}>
                  {formatted}
                </div>
              );
            })()}
          </div>
        )}

        {pendingState && (
          <div
            data-testid={`pending-page-overlay-${page.pageId}`}
            className="absolute inset-0 z-30 flex items-center justify-center bg-white/70 backdrop-blur-[1px]"
          >
            {pendingState.previewThumb && (
              <img
                src={pendingState.previewThumb}
                alt=""
                className="pointer-events-none select-none absolute inset-0 w-full h-full object-contain p-8 opacity-25"
              />
            )}
            <div className="relative z-10 max-w-sm w-full mx-6 rounded-xl border border-slate-200/90 bg-white/95 shadow-lg px-5 py-4 text-center">
              {pendingState.status === "running" && (
                <>
                  <Loader2 className="w-7 h-7 text-emerald-600 animate-spin mx-auto mb-2.5" />
                  <p className="text-sm font-semibold text-slate-800">
                    원본 {pendingState.sourcePageNumber}p 구조 추출·검증 중
                    {pendingState.iter ? ` (iter ${pendingState.iter})` : ""}
                  </p>
                  <p className="text-xs text-slate-500 mt-1 break-keep">
                    {pendingState.message || "PDF 레이아웃 정밀 분석 진행 중..."}
                  </p>
                  {(pendingState.verdict || pendingState.spanScore !== undefined && pendingState.spanScore !== null) && (
                    <p className="text-[11px] font-medium text-emerald-700 mt-1.5">
                      {pendingState.verdict ? `판정: ${pendingState.verdict}` : ""}
                      {pendingState.verdict && pendingState.spanScore !== null && pendingState.spanScore !== undefined ? " · " : ""}
                      {pendingState.spanScore !== null && pendingState.spanScore !== undefined
                        ? `일치율 ${pendingState.spanScore}%`
                        : ""}
                    </p>
                  )}
                  {onCancelPendingPage && (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        onCancelPendingPage(page.pageId);
                      }}
                      className="mt-3 px-3 py-1 rounded border border-slate-200 text-xs font-medium text-slate-600 hover:bg-slate-50"
                    >
                      작업 중단
                    </button>
                  )}
                </>
              )}

              {pendingState.status === "queued" && (
                <>
                  <Clock className="w-7 h-7 text-slate-400 mx-auto mb-2.5" />
                  <p className="text-sm font-semibold text-slate-700">
                    변환 대기 중 ({pendingState.queuePosition ?? "-"}/{pendingState.totalInJob ?? "-"})
                  </p>
                  <p className="text-xs text-slate-500 mt-1">
                    원본 {pendingState.sourcePageNumber}p — 앞 페이지 변환이 끝나면 순서대로 실행됩니다
                  </p>
                  {onCancelPendingPage && (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        onCancelPendingPage(page.pageId);
                      }}
                      className="mt-3 px-3 py-1 rounded border border-slate-200 text-xs font-medium text-slate-500 hover:bg-slate-50"
                    >
                      대기 취소
                    </button>
                  )}
                </>
              )}

              {(pendingState.status === "failed" || pendingState.status === "cancelled") && (
                <>
                  <AlertTriangle className="w-7 h-7 text-amber-500 mx-auto mb-2.5" />
                  <p className="text-sm font-semibold text-slate-800">
                    {pendingState.status === "cancelled"
                      ? `원본 ${pendingState.sourcePageNumber}p 변환이 중단되었습니다`
                      : `원본 ${pendingState.sourcePageNumber}p 변환 실패`}
                  </p>
                  {(pendingState.error || pendingState.message) && (
                    <p className="text-xs text-slate-500 mt-1 break-words">
                      {pendingState.error || pendingState.message}
                    </p>
                  )}
                  <div className="mt-3.5 flex items-center justify-center gap-2">
                    {onRetryPendingPage && (
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          onRetryPendingPage(page.pageId);
                        }}
                        className="px-3 py-1 rounded bg-emerald-600 text-white text-xs font-semibold hover:bg-emerald-700"
                      >
                        다시 시도
                      </button>
                    )}
                    {onRemovePendingPage && (
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          onRemovePendingPage(page.pageId);
                        }}
                        className="px-3 py-1 rounded border border-slate-200 text-xs font-medium text-slate-600 hover:bg-slate-50"
                      >
                        페이지 제거
                      </button>
                    )}
                  </div>
                </>
              )}
            </div>
          </div>
        )}
      </div>

      {/* Page gap; the PDF page break falls here. 이음매 없는 지면은 붙인다. */}
      {!seamless && <div className="h-6" />}
    </section>
    </CanvasKeyLayerContext.Provider>
  );
};
