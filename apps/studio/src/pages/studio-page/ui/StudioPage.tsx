import React from "react";

import { useWorkspaceSessionStore } from "@/entities/workspace-session";
import { useComposerDocBinding } from "@/features/ai-composer";
import { AiAttachLayer, registerWorkspaceAi, useAiScopeLiveSync } from "@/features/ai-workspace";
import { registerCitationNavigation, registerEvidenceFocusAi, useEvidenceFocusSync, useEvidenceStaleCheck } from "@/features/evidence-focus";
import { GlobalUndoToastHost, useGlobalStudioShortcuts } from "@/features/command-bus";
import { registerSlotAiActions } from "@/features/compose-slot-ai";
import { useActiveDiffStore } from "@/features/document-diff";
import { registerAgentDraftSync, StartChooserHost } from "@/features/manage-documents";
import { DeckCardPreview, registerKnowledgeDeckAi, useKnowledgeDeckBootstrap } from "@/features/knowledge-deck-ai";
import { SlotFormattingSubToolbar } from "@/features/edit-slot-richtext";
import { ExportFlowHost } from "@/features/export-import-vdoc";
import { NextBlankPill } from "@/features/fill-progress";
import { useActiveSlotEditorStore } from "@vibe/slot-editor";
import { useMutateCanvasBlocks } from "@/features/mutate-canvas-blocks";
import { usePdfScaffoldSync } from "@/features/mutate-document-pages";
import { PlaygroundBanner, useLabMode } from "@/features/playground";
import { HoverPagePeekCard } from "@/features/peek-page";
import { useWorkspaceBootstrap, useWorkspaceUrlSync } from "@/features/workspace-persistence";
import { useZoomHierarchySync } from "@/features/zoom-hierarchy";
import { DocumentPreviewPanel, OutlinePreviewSidebar } from "@/widgets/outline-preview-sidebar";
import { ResourceManagerSplitViewport, ResourcePreviewHost } from "@/widgets/resource-manager";
import { SlotInspectorDrawer } from "@/widgets/slot-inspector-drawer";
import { StudioActivityBar } from "@/widgets/studio-activity-bar";
import { PageTabBar, StudioTopRibbon } from "@/widgets/studio-top-ribbon";
import { VDocPageCanvas } from "@/widgets/vdoc-page-canvas";

/**
 * 전역 부작용(URL · 단축키 · 줌 위계 · 근거 · AI 범위)은 여기서 한 번씩만 건다.
 * 아무것도 그리지 않는 별도 컴포넌트로 둔다 — 이 훅들은 활성 문서 · 줌 · 선택 슬롯을 구독하므로
 * 작업 공간 루트에 두면 문서 전환 · 줌 · 슬롯 클릭마다 화면 전체가 다시 그려졌다.
 */
const StudioGlobalEffects: React.FC<{ blocks: ReturnType<typeof useMutateCanvasBlocks> }> = ({ blocks }) => {
  useWorkspaceUrlSync();
  useGlobalStudioShortcuts({
    onCopySelectedBlock: blocks.copySelectedBlock,
    onPasteBlock: () => blocks.pasteBlock(),
    onDeleteSelectedBlock: blocks.deleteSelectedBlock,
    onFocusCanvas: () => {
      document.querySelector<HTMLElement>("[data-vdoc-canvas-main]")?.focus({ preventScroll: true });
    },
  });
  useZoomHierarchySync();
  usePdfScaffoldSync();
  useKnowledgeDeckBootstrap();
  useEvidenceFocusSync();
  useEvidenceStaleCheck();
  useComposerDocBinding();
  useAiScopeLiveSync();
  // AI 런타임 확장 지점: 기능마다 도구 · 컨텍스트 · 액션을 등록한다 (Composer · 인라인 공용).
  React.useEffect(() => {
    const offs = [registerWorkspaceAi(), registerSlotAiActions(), registerKnowledgeDeckAi(), registerCitationNavigation(), registerEvidenceFocusAi(), registerAgentDraftSync()];
    return () => offs.forEach((off) => off());
  }, []);
  return null;
};

const StudioWorkspace: React.FC = () => {
  const blocks = useMutateCanvasBlocks();

  const currentPhase = useWorkspaceSessionStore((s) => s.currentPhase);
  const activeDiff = useActiveDiffStore((s) => s.activeDiff);
  // 실험실 모드(플레이그라운드 초안)면 화면 전체 색을 바꾼다 — styles.css 의 [data-studio-mode="lab"]
  const lab = useLabMode();
  // S4: 글자를 고르기 전에는 서식 툴바를 숨긴다 (첫 화면 막대 줄이기). 칸을 눌러 편집을 시작하면 나타난다.
  const editingText = useActiveSlotEditorStore((s) => Boolean(s.activeEditor && !s.activeEditor.isDestroyed));

  return (
    <div
      data-studio-mode={lab ? "lab" : "project"}
      className="h-screen w-screen flex flex-col bg-[#f4f5f7] text-slate-900 overflow-hidden select-none"
    >
      <StudioTopRibbon />

      <div className="flex-1 flex overflow-hidden relative">
        <StudioActivityBar />
        <DocumentPreviewPanel />
        <OutlinePreviewSidebar />

        {/* 중앙 에디터 작업 공간: 페이지 탭바 + 서식 툴바 + 중앙 캔버스 (좌/우 사이드바 사이에만 배치) */}
        <div className="flex-1 flex flex-col overflow-hidden min-w-0">
          <PageTabBar />
          <PlaygroundBanner />

          {currentPhase === "drafting" && !activeDiff && editingText && (
            <SlotFormattingSubToolbar onTableCommand={blocks.runTableCommand} />
          )}

          <div className="relative flex-1 min-h-0 flex flex-col">
            <VDocPageCanvas />
            {/* N2: 다음 빈칸 하나만 — 막대를 늘리지 않는 떠 있는 알약 */}
            {currentPhase === "drafting" && !activeDiff && !lab && <NextBlankPill />}
          </div>
        </div>

        {/* 에디터 캔버스와 Composer 사이에 도킹되는 원문 뷰어 스플릿 패널 */}
        <DeckCardPreview />

        {/* 에디터 우측에 도킹되는 독립 Resource Manager 스플릿 패널 */}
        <ResourceManagerSplitViewport />

        <SlotInspectorDrawer />
      </div>

      <GlobalUndoToastHost />
      <StartChooserHost />
      <ExportFlowHost />
      <HoverPagePeekCard />
      <AiAttachLayer />
      <ResourcePreviewHost />
      {/* 마지막 자식: 예전처럼 다른 패널의 effect 가 먼저 돈 뒤에 전역 effect 가 돈다. */}
      <StudioGlobalEffects blocks={blocks} />
    </div>
  );
};

/** 서버(원장)에서 작업 공간을 불러온 뒤에만 스튜디오를 그린다. */
export const StudioPage: React.FC = () => {
  const { status, error, retry } = useWorkspaceBootstrap();

  if (status === "ready") return <StudioWorkspace />;

  return (
    <div
      data-testid="workspace-boot-screen"
      className="h-screen w-screen flex items-center justify-center bg-[#f4f5f7] text-slate-700"
    >
      {status === "loading" ? (
        <p className="text-sm font-medium">작업 공간을 불러오는 중…</p>
      ) : (
        <div className="flex flex-col items-center gap-3 max-w-md text-center px-4">
          <p className="text-sm font-semibold text-rose-700">작업 공간을 불러오지 못했습니다.</p>
          <p className="text-xs text-slate-500 break-all">{error}</p>
          <p className="text-xs text-slate-500">API 서버(`pnpm dev:api`, 포트 8090)가 켜져 있는지 확인하세요.</p>
          <button
            type="button"
            onClick={retry}
            className="px-3 py-1.5 rounded-lg bg-slate-900 text-white text-xs font-semibold cursor-pointer"
          >
            다시 시도
          </button>
        </div>
      )}
    </div>
  );
};
