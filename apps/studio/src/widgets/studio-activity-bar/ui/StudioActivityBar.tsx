import React, { useMemo } from "react";
import {
  BookMarked,
  FileText,
  FlaskConical,
  GitBranch,
  HelpCircle,
  LayoutGrid,
  Settings,
} from "lucide-react";

import { useAiStagingStore } from "@/entities/ai-staging";
import { selectActiveDocument, useStudioDocumentStore } from "@/entities/vdoc-document";
import { useWorkspaceLayoutStore, type ActivityBarTab } from "@/entities/workspace-layout";
import { StudioAgentSettingsButton } from "@/features/agent-settings";
import { useWorkingPagesByDoc } from "@/features/document-revisions";

/**
 * 인지 부하 감소(Recognition over Recall) × 작업 순서 기반 좌측 내비게이션:
 * - 아이콘만 두지 않고 1단어 한글 라벨을 함께 보여 호버 없이 즉시 파악
 * - 작업 순서대로 배치: ① 내 문서 → ② 레퍼런스(참고 스타일) → ③ 템플릿(서식 블록) → ④ 실험실(실험) → ⑤ 기록(버전)
 */
const NAV_ITEMS: Array<{
  id: ActivityBarTab;
  shortLabel: string;
  label: string;
  icon: React.ReactNode;
  testId: string;
}> = [
  {
    id: "explorer",
    shortLabel: "내 문서",
    label: "내 문서 · 지금 만들고 있는 문서와 페이지 목차",
    icon: <FileText className="w-[18px] h-[18px]" strokeWidth={1.75} />,
    testId: "activity-tab-explorer",
  },
  {
    id: "reference",
    shortLabel: "레퍼런스",
    label: "레퍼런스 · 따라 할 잘 만든 문서의 뼈대와 스타일 (타사 수치 복사 금지)",
    icon: <BookMarked className="w-[18px] h-[18px]" strokeWidth={1.75} />,
    testId: "activity-tab-reference",
  },
  {
    id: "assets",
    shortLabel: "템플릿",
    label: "템플릿 · 표·카드·표지 등 서식 블록과 템플릿",
    icon: <LayoutGrid className="w-[18px] h-[18px]" strokeWidth={1.75} />,
    testId: "activity-tab-assets",
  },
  {
    id: "playground",
    shortLabel: "실험실",
    label: "실험실 · 원본을 건드리지 않고 마음껏 실험하는 공간",
    icon: <FlaskConical className="w-[18px] h-[18px]" strokeWidth={1.75} />,
    testId: "activity-tab-playground",
  },
  {
    id: "source-control",
    shortLabel: "기록",
    label: "변경 기록 · 변경 내역과 이전 버전 보관함",
    icon: <GitBranch className="w-[18px] h-[18px]" strokeWidth={1.75} />,
    testId: "activity-tab-source-control",
  },
];

const railButton = (active: boolean) =>
  `relative w-12 py-1.5 rounded-lg flex flex-col items-center justify-center gap-0.5 cursor-pointer transition ${
    active
      ? "bg-[#e9e7e2] text-[#151515] font-semibold"
      : "text-[#6b6962] hover:bg-[#efeff1] hover:text-[#151515]"
  }`;

export const StudioActivityBar: React.FC = () => {
  const activeTab = useWorkspaceLayoutStore((s) => s.activeActivityTab);
  const leftSidebarOpen = useWorkspaceLayoutStore((s) => s.leftSidebarOpen);
  const toggleActivityTab = useWorkspaceLayoutStore((s) => s.toggleActivityTab);
  const shortcutHelpOpen = useWorkspaceLayoutStore((s) => s.shortcutHelpOpen);
  const setShortcutHelpOpen = useWorkspaceLayoutStore((s) => s.setShortcutHelpOpen);
  const stagingQueue = useAiStagingStore((s) => s.queue);
  const activeDoc = useStudioDocumentStore(selectActiveDocument);

  const activeDocIds = useMemo(() => (activeDoc ? [activeDoc.docId] : []), [activeDoc?.docId]);
  const working = useWorkingPagesByDoc(activeDocIds);
  const pageChanges = activeDoc ? (working[activeDoc.docId]?.length ?? 0) : 0;
  const sourceControlCount = Math.max(pageChanges, stagingQueue.length);

  return (
    <aside
      aria-label="작업 공간 메뉴"
      data-testid="studio-activity-bar"
      className="w-14 bg-[#fafafa] border-r border-[var(--vds-border)] flex flex-col items-center py-2 shrink-0 z-30 select-none justify-between"
    >
      <div className="w-full flex flex-col items-center gap-1">
        {NAV_ITEMS.map((item) => {
          const isActive = leftSidebarOpen && activeTab === item.id;
          const badge = item.id === "source-control" ? sourceControlCount : 0;
          return (
            <button
              key={item.id}
              type="button"
              data-testid={item.testId}
              onClick={() => toggleActivityTab(item.id)}
              title={item.label}
              className={railButton(isActive)}
            >
              {isActive && (
                <div className="absolute left-0 top-2 bottom-2 w-[2.5px] bg-[var(--vds-accent)] rounded-r" />
              )}
              {item.icon}
              <span className="text-[10px] leading-tight tracking-tight">{item.shortLabel}</span>
              {badge > 0 && (
                <span
                  data-testid="source-control-badge"
                  className="absolute top-1 right-1.5 min-w-4 h-4 px-1 rounded-full bg-[var(--vds-ink)] text-white font-sans font-semibold text-[9px] leading-none flex items-center justify-center border border-[#fafafa]"
                >
                  {badge}
                </span>
              )}
            </button>
          );
        })}
      </div>

      <div className="w-full flex flex-col items-center gap-1">
        <button
          type="button"
          data-testid="activity-help-btn"
          onClick={() => setShortcutHelpOpen(!shortcutHelpOpen)}
          title="단축키 안내 (?)"
          className={railButton(shortcutHelpOpen)}
        >
          <HelpCircle className="w-[17px] h-[17px]" strokeWidth={1.75} />
          <span className="text-[9.5px] leading-tight">도움말</span>
        </button>

        <span data-testid="activity-tab-settings" title="스튜디오 & AI 설정">
          <StudioAgentSettingsButton className={railButton(false)}>
            <Settings className="w-[17px] h-[17px]" strokeWidth={1.75} />
            <span className="text-[9.5px] leading-tight">설정</span>
          </StudioAgentSettingsButton>
        </span>
      </div>
    </aside>
  );
};
