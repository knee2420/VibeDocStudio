import React from "react";

import { selectActiveDocument, useStudioDocumentStore } from "@/entities/vdoc-document";
import { SIDEBAR_WIDTH, useWorkspaceLayoutStore } from "@/entities/workspace-layout";
import { usePlaygroundDocIds } from "@/features/playground";
import { useOutlineSelector } from "@/features/zoom-hierarchy";
import { useDragResize } from "@/shared/lib";
import { CollapsedPanelRail } from "@/shared/ui";
import { ReferenceManagerWidget } from "@/widgets/vdoc-page-canvas";

import { FigmaAssetsSidebarPanel } from "./FigmaAssetsSidebarPanel";
import { OutlineExplorer } from "./OutlineExplorer";
import { PlaygroundOpenNotice, PlaygroundSidebarPanel } from "./PlaygroundSidebarPanel";
import { SourceControlSidebarPanel } from "./SourceControlSidebarPanel";

/**
 * 좌측 사이드바: 최좌측 액티비티 바 탭(Layers · Source Control · Assets · Reference · Playground)에 따라 패널을 전환한다.
 */
export const OutlinePreviewSidebar: React.FC = () => {
  // 문서 객체를 구독하면 타이핑마다 사이드바 전체가 다시 그려진다. ID 만 본다.
  const activeDocId = useStudioDocumentStore((s) => selectActiveDocument(s)?.docId);
  const leftSidebarOpen = useWorkspaceLayoutStore((s) => s.leftSidebarOpen);
  const setLeftSidebarOpen = useWorkspaceLayoutStore((s) => s.setLeftSidebarOpen);
  const sidebarWidth = useWorkspaceLayoutStore((s) => s.sidebarWidth);
  const setSidebarWidth = useWorkspaceLayoutStore((s) => s.setSidebarWidth);
  const resetSidebarWidth = useWorkspaceLayoutStore((s) => s.resetSidebarWidth);
  const activeActivityTab = useWorkspaceLayoutStore((s) => s.activeActivityTab);
  const { onResizeStart } = useDragResize({ axis: "x", size: sidebarWidth, onResize: setSidebarWidth });
  const visibleNodeCount = useOutlineSelector((p) => p.visibleNodes.length);
  const playgroundDocIds = usePlaygroundDocIds();

  if (!activeDocId) return null;

  if (!leftSidebarOpen) {
    return (
      <CollapsedPanelRail
        side="left"
        label="Documents & Elements"
        badgeCount={visibleNodeCount}
        tone="sky"
        onExpand={() => setLeftSidebarOpen(true)}
        testId="left-sidebar-collapsed-rail"
      />
    );
  }

  return (
    <aside
      data-testid="project-outliner-sidebar"
      style={{ width: `${sidebarWidth}px` }}
      className="fig-panel relative bg-white border-r border-[var(--fig-border)] flex flex-col shrink-0 select-none overflow-hidden"
    >
      <div
        data-testid="sidebar-resize-handle"
        onMouseDown={onResizeStart}
        onDoubleClick={resetSidebarWidth}
        title={`드래그하여 너비 조절 · 더블클릭 시 기본 너비(${SIDEBAR_WIDTH.default}px) 복원`}
        className="absolute right-0 top-0 bottom-0 w-1.5 hover:w-2 cursor-col-resize hover:bg-[var(--vds-accent)]/30 active:bg-[var(--vds-accent)]/50 transition-all z-30"
      />

      {activeActivityTab === "source-control" ? (
        <SourceControlSidebarPanel />
      ) : activeActivityTab === "playground" ? (
        <PlaygroundSidebarPanel />
      ) : activeActivityTab === "assets" ? (
        <FigmaAssetsSidebarPanel />
      ) : activeActivityTab === "reference" ? (
        <ReferenceManagerWidget isSplit={false} />
      ) : activeDocId && playgroundDocIds.has(activeDocId) ? (
        // 파일 트리(Layers)는 프로젝트 자리 — 플레이그라운드 초안의 트리는 플레이그라운드 탭에서 본다
        <PlaygroundOpenNotice />
      ) : (
        <OutlineExplorer activeDocId={activeDocId} />
      )}
    </aside>
  );
};
