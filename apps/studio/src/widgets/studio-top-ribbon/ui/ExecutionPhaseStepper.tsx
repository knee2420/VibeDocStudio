import React from "react";
import { FileEdit, GitBranch, LayoutTemplate } from "lucide-react";

import type { WorkbenchPhase } from "@vibe/vdoc-schema";

import { useSwitchWorkbenchPhase } from "@/features/switch-workbench-phase";

const PHASES: {
  id: WorkbenchPhase;
  step: string;
  label: string;
  desc: string;
  icon: React.FC<{ className?: string }>;
}[] = [
  {
    id: "storylining",
    step: "1단계",
    label: "기획",
    desc: "레퍼런스와 자료를 바탕으로 목차와 흐름 잡기",
    icon: GitBranch,
  },
  {
    id: "templating",
    step: "2단계",
    label: "서식",
    desc: "목차마다 어울리는 표·카드·표지 서식 배치",
    icon: LayoutTemplate,
  },
  {
    id: "drafting",
    step: "3단계",
    label: "집필",
    desc: "A4 종이 위에서 칸마다 본문 쓰기",
    icon: FileEdit,
  },
];

export const ExecutionPhaseStepper: React.FC = () => {
  const { currentPhase, switchPhase } = useSwitchWorkbenchPhase();

  return (
    <div
      data-testid="execution-phase-stepper"
      className="inline-flex items-center gap-1 p-1 rounded-xl bg-slate-100 border border-slate-200/90"
    >
      {PHASES.map((p) => {
        const Icon = p.icon;
        const active = currentPhase === p.id;
        return (
          <button
            key={p.id}
            type="button"
            data-testid={`phase-step-${p.id}`}
            title={`${p.step}: ${p.label} — ${p.desc} (바꿔도 쓴 내용은 그대로)`}
            onClick={() => switchPhase(p.id)}
            className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs transition cursor-pointer ${
              active
                ? "bg-[var(--vds-accent)] text-white font-bold shadow-2xs"
                : "text-slate-600 hover:text-slate-900 hover:bg-white/70 font-medium"
            }`}
          >
            <Icon className="w-3.5 h-3.5 shrink-0" />
            <span className="text-[10px] opacity-80 font-mono">{p.step}</span>
            <span>{p.label}</span>
          </button>
        );
      })}
    </div>
  );
};

