import React, { useEffect, useState } from "react";
import { useShallow } from "zustand/react/shallow";
import {
  Columns,
  FileEdit,
  GitBranch,
  LayoutTemplate,
  PanelLeft,
  PanelRight,
  Redo2,
  Square,
  Undo2,
} from "lucide-react";

import { useActiveSlotEditorStore } from "@vibe/slot-editor";
import type { WorkbenchPhase } from "@vibe/vdoc-schema";

import { useAiStagingStore } from "@/entities/ai-staging";
import {
  SaveConflictPill,
  selectActiveDocument,
  useStudioDocumentStore,
} from "@/entities/vdoc-document";
import { selectActiveProject, useProjectStore } from "@/entities/vdoc-project";
import { useWorkspaceLayoutStore } from "@/entities/workspace-layout";
import { selectCurrentReferenceId, useReferenceStore } from "@/entities/reference-manager";
import { useWorkspaceSessionStore } from "@/entities/workspace-session";
import { VDocFileActionButtons } from "@/features/export-import-vdoc";
import { DocumentLifecycleMenuItems } from "@/features/manage-documents";
import { ImportPdfButton } from "@/features/import-pdf-form";
import { useLabMode } from "@/features/playground";
import { useSwitchWorkbenchPhase } from "@/features/switch-workbench-phase";
import { useHistoryStore } from "@/shared/lib";

import { ScaffoldJobStatusPill } from "./ScaffoldJobStatusPill";

/**
 * 작업 단계 3개.
 * - N3 (매핑) · S5 (툴팁에 숨은 설명): 마우스를 올리면 늦게 뜨는 브라우저 툴팁 대신,
 *   그 단계로 가면 화면이 어떻게 바뀌는지(왼쪽 · 가운데 · 오른쪽)를 바로 그림으로 보여 준다.
 */
const PHASE_STEPS: ReadonlyArray<{
  id: WorkbenchPhase;
  step: string;
  label: string;
  desc: string;
  layout: { left: string; center: string; right: string };
  icon: React.FC<{ className?: string }>;
}> = [
  {
    id: "storylining",
    step: "1단계",
    label: "1. 기획",
    desc: "레퍼런스와 자료를 바탕으로 문서 목차와 설득 흐름 잡기",
    layout: { left: "레퍼런스 목차", center: "내 목차 만들기", right: "접힘" },
    icon: GitBranch,
  },
  {
    id: "templating",
    step: "2단계",
    label: "2. 서식",
    desc: "목차마다 어울리는 표·카드·표지 서식 배치",
    layout: { left: "내 목차", center: "A4 서식 배치", right: "템플릿 고르기" },
    icon: LayoutTemplate,
  },
  {
    id: "drafting",
    step: "3단계",
    label: "3. 집필",
    desc: "A4 페이지에서 AI 도우미와 함께 본문 집필 및 마감",
    layout: { left: "페이지 목차", center: "A4 본문 쓰기", right: "AI 도우미 · 자료" },
    icon: FileEdit,
  },
];

/** N3: 단계 버튼에 마우스를 올리면 바로 뜨는 화면 배치 미리보기. */
const PhaseLayoutPreview: React.FC<{ phase: (typeof PHASE_STEPS)[number]; active: boolean }> = ({ phase, active }) => (
  <div
    role="tooltip"
    data-testid={`phase-preview-${phase.id}`}
    className="absolute left-1/2 -translate-x-1/2 top-7 z-50 w-64 rounded-lg bg-white border border-slate-200 shadow-xl p-2.5 text-left pointer-events-none"
  >
    <div className="text-[11px] font-semibold text-slate-900">
      {phase.label}
      {active && <span className="ml-1 text-[10px] text-[var(--vds-accent)]">(지금 여기)</span>}
    </div>
    <p className="mt-0.5 text-[10.5px] text-slate-500 leading-snug">{phase.desc}</p>
    <div className="mt-2 grid grid-cols-[1fr_1.6fr_1fr] gap-1 h-14 text-[9.5px] text-center">
      <div className="rounded bg-slate-100 border border-slate-200 flex items-center justify-center px-1 text-slate-600">{phase.layout.left}</div>
      <div className="rounded bg-[var(--vds-accent-soft)] border border-[var(--vds-accent-border)] flex items-center justify-center px-1 text-[var(--vds-accent)] font-semibold">
        {phase.layout.center}
      </div>
      <div className="rounded bg-slate-100 border border-slate-200 flex items-center justify-center px-1 text-slate-600">{phase.layout.right}</div>
    </div>
    <p className="mt-1.5 text-[10px] text-slate-400">눌러서 바꿔도 쓴 내용은 그대로예요</p>
  </div>
);

const selectRibbonDocFields = (s: Parameters<typeof selectActiveDocument>[0]) => {
  const d = selectActiveDocument(s);
  return d ? { docId: d.docId, title: d.title, status: d.status, totalValueText: d.totalValueText } : null;
};

export const StudioTopRibbon: React.FC = () => {
  const [activeMenu, setActiveMenu] = useState<string | null>(null);
  const [hoverPhase, setHoverPhase] = useState<WorkbenchPhase | null>(null);

  const doc = useStudioDocumentStore(useShallow(selectRibbonDocFields));
  const totalUndoCount = useHistoryStore((s) => s.past.length);
  const totalRedoCount = useHistoryStore((s) => s.future.length);
  const undoHistory = useHistoryStore((s) => s.undo);
  const redoHistory = useHistoryStore((s) => s.redo);
  const activeEditor = useActiveSlotEditorStore((s) => s.activeEditor);
  const [, setEditorTick] = useState(0);

  useEffect(() => {
    const ed = activeEditor && !activeEditor.isDestroyed ? activeEditor : null;
    if (!ed) return;
    const bump = () => setEditorTick((t) => t + 1);
    ed.on("transaction", bump);
    return () => {
      ed.off("transaction", bump);
    };
  }, [activeEditor]);

  const editor = activeEditor && !activeEditor.isDestroyed ? activeEditor : null;
  const canUndo = Boolean(editor?.can().undo()) || totalUndoCount > 0;
  const canRedo = Boolean(editor?.can().redo()) || totalRedoCount > 0;

  const activeProject = useProjectStore(selectActiveProject);
  const lab = useLabMode();
  const { currentPhase, switchPhase } = useSwitchWorkbenchPhase();
  const referenceId = useReferenceStore(selectCurrentReferenceId);
  const boundReferenceCount = useReferenceStore((s) => s.bound.length);

  const isAiRunning = useAiStagingStore((s) => s.isRunning);
  const abortAiRun = useAiStagingStore((s) => s.abortRun);

  const openReference = useWorkspaceSessionStore((s) => s.openReference);
  const closeAllReferences = useWorkspaceSessionStore((s) => s.closeAllReferences);

  const leftSidebarOpen = useWorkspaceLayoutStore((s) => s.leftSidebarOpen);
  const setLeftSidebarOpen = useWorkspaceLayoutStore((s) => s.setLeftSidebarOpen);
  const rightSidebarOpen = useWorkspaceLayoutStore((s) => s.rightSidebarOpen);
  const setRightSidebarOpen = useWorkspaceLayoutStore((s) => s.setRightSidebarOpen);
  const refPlacement = useWorkspaceLayoutStore((s) => s.refPlacement);
  const refSplitCollapsed = useWorkspaceLayoutStore((s) => s.refSplitCollapsed);
  const openReferenceSplit = useWorkspaceLayoutStore((s) => s.openReferenceSplit);
  const setRefPlacement = useWorkspaceLayoutStore((s) => s.setRefPlacement);

  const isRefSplitOpen = refPlacement === "split" && !refSplitCollapsed;
  const canOpenRefSplit = boundReferenceCount > 0 || Boolean(referenceId);
  const handleToggleRefSplit = () => {
    if (isRefSplitOpen) {
      setRefPlacement("closed");
      closeAllReferences();
      return;
    }
    openReferenceSplit();
    if (referenceId) openReference(referenceId);
  };

  if (!doc || !activeProject) return null;

  const handleGlobalUndo = () =>
    editor?.can().undo() ? editor.chain().focus().undo().run() : void undoHistory();
  const handleGlobalRedo = () =>
    editor?.can().redo() ? editor.chain().focus().redo().run() : void redoHistory();

  const toggleMenu = (menuName: string) => {
    setActiveMenu((prev) => (prev === menuName ? null : menuName));
  };

  const textMenuBtn = (name: string) =>
    `px-2 py-1 rounded text-xs font-medium cursor-pointer transition ${
      activeMenu === name
        ? "bg-slate-200 text-slate-900"
        : "text-slate-600 hover:bg-slate-200/70 hover:text-slate-900"
    }`;

  return (
    <header
      data-testid="studio-top-ribbon"
      className="relative h-9 bg-[#f6f6f6] text-slate-700 px-2.5 flex items-center justify-between gap-3 shrink-0 z-40 select-none border-b border-slate-200/80"
    >
      {/* Left: Brand Icon + Desktop Menus (File · Edit · View) */}
      <div className="flex items-center gap-1 shrink-0">
        <img
          src="/favicon.png"
          alt="VibeDocStudio"
          className="w-5 h-5 rounded object-cover border border-slate-200 bg-white shrink-0 mr-1"
        />

        {/* File Menu */}
        <div className="relative">
          <button
            type="button"
            onClick={() => toggleMenu("file")}
            className={textMenuBtn("file")}
          >
            파일
          </button>
          {activeMenu === "file" && (
            <div className="absolute left-0 top-7 z-50 w-60 rounded-lg bg-white border border-slate-200 shadow-xl p-1 text-xs text-slate-700 space-y-0.5 [&_button]:text-slate-700 [&_button:hover]:bg-slate-100 [&_button:hover]:text-slate-900">
              <DocumentLifecycleMenuItems onActionDone={() => setActiveMenu(null)} />
              <div className="my-1 border-t border-slate-100" />
              <ImportPdfButton onActionDone={() => setActiveMenu(null)} />
              <div className="my-1 border-t border-slate-100" />
              <VDocFileActionButtons onActionDone={() => setActiveMenu(null)} />
            </div>
          )}
        </div>

        {/* Edit Menu */}
        <div className="relative">
          <button
            type="button"
            onClick={() => toggleMenu("edit")}
            className={textMenuBtn("edit")}
          >
            편집
          </button>
          {activeMenu === "edit" && (
            <div className="absolute left-0 top-7 z-50 w-48 rounded-lg bg-white border border-slate-200 shadow-xl p-1 text-xs text-slate-700 space-y-0.5">
              <button
                type="button"
                disabled={totalUndoCount === 0}
                onClick={() => {
                  handleGlobalUndo();
                  setActiveMenu(null);
                }}
                className="w-full text-left px-2 py-1.5 rounded hover:bg-slate-100 disabled:opacity-40 flex items-center justify-between cursor-pointer"
              >
                <span>되돌리기</span>
                <span className="font-mono text-[10px] text-slate-400">Ctrl+Z</span>
              </button>
              <button
                type="button"
                disabled={totalRedoCount === 0}
                onClick={() => {
                  handleGlobalRedo();
                  setActiveMenu(null);
                }}
                className="w-full text-left px-2 py-1.5 rounded hover:bg-slate-100 disabled:opacity-40 flex items-center justify-between cursor-pointer"
              >
                <span>다시 하기</span>
                <span className="font-mono text-[10px] text-slate-400">Ctrl+Y</span>
              </button>
            </div>
          )}
        </div>

        {/* View Menu */}
        <div className="relative">
          <button
            type="button"
            onClick={() => toggleMenu("view")}
            className={textMenuBtn("view")}
          >
            보기
          </button>
          {activeMenu === "view" && (
            <div className="absolute left-0 top-7 z-50 w-48 rounded-lg bg-white border border-slate-200 shadow-xl p-1 text-xs text-slate-700 space-y-0.5">
              <button
                type="button"
                onClick={() => {
                  setLeftSidebarOpen(!leftSidebarOpen);
                  setActiveMenu(null);
                }}
                className="w-full text-left px-2 py-1.5 rounded hover:bg-slate-100 flex items-center justify-between cursor-pointer"
              >
                <span>왼쪽 패널 열기 · 닫기</span>
                <span className="font-mono text-[10px] text-slate-400">
                  {leftSidebarOpen ? "닫기" : "열기"}
                </span>
              </button>
              <button
                type="button"
                onClick={() => {
                  setRightSidebarOpen(!rightSidebarOpen);
                  setActiveMenu(null);
                }}
                className="w-full text-left px-2 py-1.5 rounded hover:bg-slate-100 flex items-center justify-between cursor-pointer"
              >
                <span>오른쪽 패널 열기 · 닫기</span>
                <span className="font-mono text-[10px] text-slate-400">
                  {rightSidebarOpen ? "닫기" : "열기"}
                </span>
              </button>
            </div>
          )}
        </div>
      </div>

      {/* Center: Phase 1/2/3 단계 전환 + 창 제목 */}
      <div className="flex-1 flex items-center justify-center gap-3 min-w-0 px-4">
        <div
          data-testid="execution-phase-stepper"
          role="group"
          aria-label="작업 단계"
          className="h-6 p-0.5 rounded-full bg-slate-200/75 flex items-center gap-0.5 shrink-0"
        >
          {PHASE_STEPS.map((p) => {
            const Icon = p.icon;
            const active = currentPhase === p.id;
            return (
              <div
                key={p.id}
                className="relative"
                onMouseEnter={() => setHoverPhase(p.id)}
                onMouseLeave={() => setHoverPhase((h) => (h === p.id ? null : h))}
              >
                <button
                  type="button"
                  data-testid={`phase-step-${p.id}`}
                  aria-pressed={active}
                  aria-describedby={hoverPhase === p.id ? `phase-preview-${p.id}` : undefined}
                  onClick={() => switchPhase(p.id)}
                  className={`h-5 px-2 rounded-full inline-flex items-center gap-1 text-[11px] font-semibold cursor-pointer transition ${
                    active ? "bg-white text-[var(--vds-accent)] shadow-2xs" : "text-[var(--vds-ink-secondary)] hover:text-[var(--vds-ink)]"
                  }`}
                >
                  <Icon className="w-3 h-3" />
                  <span>{p.label}</span>
                </button>
                {hoverPhase === p.id && <PhaseLayoutPreview phase={p} active={active} />}
              </div>
            );
          })}
        </div>
        <span className={`text-xs font-medium truncate ${lab ? "text-[var(--vds-ink)]" : "text-[var(--vds-ink-secondary)]"}`}>
          {lab ? "실험실" : activeProject.title} — {doc.title}
        </span>
      </div>

      {/* Right: Status Pills & Antigravity-style Layout Toggles */}
      <div className="flex items-center gap-1 shrink-0 text-xs">
        {isAiRunning && (
          <button
            type="button"
            data-testid="ai-abort-btn"
            onClick={abortAiRun}
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-rose-600 hover:bg-rose-700 text-white text-[11px] font-bold shadow-xs animate-pulse cursor-pointer mr-1"
            title="AI 도우미가 쓰는 중인 작업을 바로 멈춰요 (Esc)"
          >
            <Square className="w-2.5 h-2.5 fill-current" />
            중단
          </button>
        )}

        <SaveConflictPill />
        <ScaffoldJobStatusPill />

        <button
          type="button"
          onMouseDown={(e) => e.preventDefault()}
          disabled={!canUndo}
          onClick={handleGlobalUndo}
          title="실행 취소 (Ctrl+Z)"
          data-testid="header-undo-btn"
          data-undo-anchor=""
          className="w-7 h-7 rounded-md flex items-center justify-center cursor-pointer transition text-slate-600 hover:bg-slate-200/70 hover:text-slate-900 disabled:text-slate-300 disabled:hover:bg-transparent disabled:cursor-default"
        >
          <Undo2 className="w-4 h-4" />
        </button>
        <button
          type="button"
          onMouseDown={(e) => e.preventDefault()}
          disabled={!canRedo}
          onClick={handleGlobalRedo}
          title="다시 실행 (Ctrl+Y)"
          className="w-7 h-7 rounded-md flex items-center justify-center cursor-pointer transition text-slate-600 hover:bg-slate-200/70 hover:text-slate-900 disabled:text-slate-300 disabled:hover:bg-transparent disabled:cursor-default"
        >
          <Redo2 className="w-4 h-4" />
        </button>

        <div className="mx-0.5 h-4 w-px bg-slate-200" />

        <button
          type="button"
          data-testid="collapse-left-sidebar-btn"
          onClick={() => setLeftSidebarOpen(!leftSidebarOpen)}
          title={leftSidebarOpen ? "좌측 사이드바 접기" : "좌측 사이드바 펴기"}
          className={`w-7 h-7 rounded-md flex items-center justify-center cursor-pointer transition ${
            leftSidebarOpen
              ? "text-slate-700 hover:bg-slate-200/70"
              : "text-slate-400 hover:bg-slate-200/70 hover:text-slate-900"
          }`}
        >
          <PanelLeft className="w-4 h-4" />
        </button>

        <button
          type="button"
          data-testid="canvas-toggle-split-ref-btn"
          disabled={!isRefSplitOpen && !canOpenRefSplit}
          onClick={handleToggleRefSplit}
          className={`w-7 h-7 rounded-md flex items-center justify-center cursor-pointer transition disabled:opacity-35 ${
            isRefSplitOpen
              ? "bg-[var(--vds-accent-soft)] text-[var(--vds-accent)]"
              : "text-[var(--vds-ink-secondary)] hover:bg-[var(--vds-hover)] hover:text-[var(--vds-ink)]"
          }`}
          title={
            isRefSplitOpen
              ? "레퍼런스 분할 창 닫기"
              : "레퍼런스를 옆에 나란히 펼쳐 보기"
          }
        >
          <Columns className="w-4 h-4" />
        </button>

        <button
          type="button"
          onClick={() => setRightSidebarOpen(!rightSidebarOpen)}
          title={rightSidebarOpen ? "우측 사이드바 접기" : "우측 사이드바 펴기"}
          className={`w-7 h-7 rounded-md flex items-center justify-center cursor-pointer transition ${
            rightSidebarOpen
              ? "text-slate-700 hover:bg-slate-200/70"
              : "text-slate-400 hover:bg-slate-200/70 hover:text-slate-900"
          }`}
        >
          <PanelRight className="w-4 h-4" />
        </button>
      </div>
    </header>
  );
};
