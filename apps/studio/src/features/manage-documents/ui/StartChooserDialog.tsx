import React, { useEffect, useState } from "react";
import { create } from "zustand";
import { Compass, FilePlus2, Recycle, Shuffle, X } from "lucide-react";

import { useWorkspaceLayoutStore } from "@/entities/workspace-layout";
import { composerController } from "@/shared/ai";
import { errorMessage } from "@/shared/lib";

import { documentLifecycle } from "../model/documentLifecycle";

/**
 * N1 넛지 (똑똑한 기본값 + 큐레이션 + 복잡한 선택 구조화) · S8 슬러지 (시작 경로 없음) 해소.
 *
 * 예전에는 "새 문서 (A4)" 를 누르면 백지가 열렸다. 사용성 검증 시나리오 8개 중 가장 흔한 3개만
 * 카드로 골라 보여 주고(큐레이션), 처음 온 사람이 가장 많이 고를 카드를 미리 골라 둔다(기본값).
 * 이어서 TMP.md 의 문서 유형 갈림길(A~E)을 예/아니오 질문 2개로 줄여 추천 유형을 정한다(선택 구조화).
 * 끝나면 AI 도우미 입력창에 지시문을 "미리 써 두기만" 한다 — 보내기는 사용자가 누른다(자율성 보존).
 */

const SEEN_KEY = "vds.start-chooser.seen";

interface StartChooserState {
  open: boolean;
  setOpen: (open: boolean) => void;
}

export const useStartChooserStore = create<StartChooserState>((set) => ({
  open: false,
  setOpen: (open) => set({ open }),
}));

type StartId = "scratch" | "tuning" | "refactor";

const STARTS: ReadonlyArray<{
  id: StartId;
  title: string;
  subtitle: string;
  example: string;
  icon: React.ComponentType<{ className?: string }>;
}> = [
  {
    id: "scratch",
    title: "처음부터 한 장",
    subtitle: "키워드와 메모 몇 줄 → 1쪽 초안",
    example: "예: 신규 서비스 기획 한 장 요약",
    icon: FilePlus2,
  },
  {
    id: "tuning",
    title: "작년 문서 고쳐 쓰기",
    subtitle: "지금 문서의 80%는 그대로, 바뀐 20%만",
    example: "예: 작년 지원사업 신청서를 올해 버전으로",
    icon: Recycle,
  },
  {
    id: "refactor",
    title: "엉망인 자료 정리",
    subtitle: "회의록 · 긴 줄글 → 뼈대와 블록",
    example: "예: 녹취록 50쪽을 보고서 뼈대로",
    icon: Shuffle,
  },
];

/** TMP.md 갈림길을 두 질문으로 줄인 추천 (정해진 양식? · 평가 기준표?). */
function recommendType(hasForm: boolean, hasCriteria: boolean): { code: string; name: string; hint: string } {
  if (hasCriteria) return { code: "B", name: "기준 대응형", hint: "RFP · 심사표 항목마다 하나씩 답하는 구조" };
  if (hasForm) return { code: "A", name: "정형 서식 채움", hint: "정해진 양식의 칸을 사실 · 수치로 채우기" };
  return { code: "E", name: "자체 기획형", hint: "문제 → 해결 → 근거 → 실행 흐름으로 새로 설계" };
}

export const StartChooserHost: React.FC = () => {
  const open = useStartChooserStore((s) => s.open);
  const setOpen = useStartChooserStore((s) => s.setOpen);

  // 처음 온 사람에게는 스스로 한 번 열어 준다 (이후엔 파일 메뉴에서).
  useEffect(() => {
    try {
      if (!localStorage.getItem(SEEN_KEY)) setOpen(true);
    } catch {
      /* 저장소를 못 쓰면 자동으로 열지 않는다 */
    }
  }, [setOpen]);

  if (!open) return null;
  return (
    <StartChooserDialog
      onClose={() => {
        try {
          localStorage.setItem(SEEN_KEY, "1");
        } catch {
          /* noop */
        }
        setOpen(false);
      }}
    />
  );
};

const StartChooserDialog: React.FC<{ onClose: () => void }> = ({ onClose }) => {
  const [start, setStart] = useState<StartId>("scratch"); // 기본값: 처음 온 사람이 가장 많이 고를 카드
  const [hasForm, setHasForm] = useState(false);
  const [hasCriteria, setHasCriteria] = useState(false);
  const [title, setTitle] = useState("");
  const [memo, setMemo] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const rec = recommendType(hasForm, hasCriteria);

  const begin = async () => {
    setBusy(true);
    setError(null);
    const lifecycle = documentLifecycle();
    const layout = useWorkspaceLayoutStore.getState();
    const typeLine = `문서 유형: ${rec.code}. ${rec.name} (${rec.hint})`;
    try {
      if (start === "scratch") {
        await lifecycle.createDocument({ title: title.trim() || "새 문서", surface: "paged" });
        composerController.setDraft(
          `${typeLine}\n주제: ${title.trim() || "(주제를 적어 주세요)"}\n메모: ${memo.trim() || "(떠오르는 대로 몇 줄)"}\n\n위 내용으로 1쪽짜리 초안의 뼈대와 본문을 제안해줘.`,
        );
        layout.openRightPanel("composer");
      } else if (start === "tuning") {
        await lifecycle.duplicateActiveDocument();
        composerController.setDraft(
          `${typeLine}\n이 문서는 작년 판을 복사한 거야. 80%는 그대로 두고, 아래 바뀐 점에 해당하는 칸만 골라 고쳐서 제안해줘.\n바뀐 점: ${memo.trim() || "(올해 달라진 사실 · 수치를 적어 주세요)"}`,
        );
        layout.openRightPanel("composer");
      } else {
        layout.openRightPanel("resource-manager");
        composerController.setDraft(
          `${typeLine}\n자료함에 넣은 자료를 읽고, 다시 쓸 수 있는 뼈대(목차)와 블록으로 정리해서 제안해줘.${memo.trim() ? `\n참고: ${memo.trim()}` : ""}`,
        );
      }
      onClose();
    } catch (err) {
      setError(errorMessage(err, "시작하지 못했어요."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      data-testid="start-chooser"
      className="fixed inset-0 z-[120] bg-slate-900/40 backdrop-blur-[1px] flex items-center justify-center p-4"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-label="무엇을 하러 오셨어요?"
        onClick={(e) => e.stopPropagation()}
        className="w-[560px] max-w-full rounded-2xl bg-white border border-slate-200 shadow-2xl p-5 text-slate-800"
      >
        <div className="flex items-start justify-between gap-3">
          <div>
            <div className="flex items-center gap-1.5 text-[15px] font-semibold">
              <Compass className="w-4 h-4" /> 무엇을 하러 오셨어요?
            </div>
            <p className="mt-0.5 text-[12px] text-slate-500">하나만 고르면 AI 도우미가 첫 지시문을 써 둘게요. 보내기는 직접 누르세요.</p>
          </div>
          <button type="button" onClick={onClose} title="닫기" className="p-1 rounded hover:bg-slate-100 text-slate-400 cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="mt-4 grid grid-cols-3 gap-2">
          {STARTS.map((s) => {
            const Icon = s.icon;
            const on = start === s.id;
            return (
              <button
                key={s.id}
                type="button"
                data-testid={`start-card-${s.id}`}
                aria-pressed={on}
                onClick={() => setStart(s.id)}
                className={`relative text-left rounded-xl border p-3 cursor-pointer transition ${
                  on ? "border-[var(--vds-accent)] bg-[var(--vds-accent-soft)]" : "border-slate-200 hover:bg-slate-50"
                }`}
              >
                {s.id === "scratch" && (
                  <span className="absolute -top-2 right-2 px-1.5 py-px rounded-full bg-[var(--vds-accent)] text-white text-[9.5px] font-semibold">
                    처음이면 이것
                  </span>
                )}
                <Icon className={`w-4 h-4 ${on ? "text-[var(--vds-accent)]" : "text-slate-500"}`} />
                <div className="mt-1.5 text-[12.5px] font-semibold">{s.title}</div>
                <div className="text-[11px] text-slate-500 leading-snug">{s.subtitle}</div>
                <div className="mt-1 text-[10.5px] text-slate-400">{s.example}</div>
              </button>
            );
          })}
        </div>

        <div className="mt-4 space-y-1.5 text-[12px]">
          <YesNo label="회사 · 기관이 정해 준 양식이 있나요?" value={hasForm} onChange={setHasForm} testId="start-q-form" />
          <YesNo label="심사표 · RFP 같은 평가 기준이 있나요?" value={hasCriteria} onChange={setHasCriteria} testId="start-q-criteria" />
          <div data-testid="start-recommendation" className="rounded-lg bg-slate-50 border border-slate-200 px-2.5 py-1.5 text-[11.5px]">
            추천 유형 <b>{rec.code}. {rec.name}</b> <span className="text-slate-500">— {rec.hint}</span>
          </div>
        </div>

        <div className="mt-3 grid grid-cols-1 gap-1.5">
          {start === "scratch" && (
            <input
              data-testid="start-title"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="문서 제목 · 주제 (예: 클로드 카드 2030 상품안내장)"
              className="h-8 rounded-lg border border-slate-200 px-2.5 text-[12px]"
            />
          )}
          <textarea
            data-testid="start-memo"
            value={memo}
            onChange={(e) => setMemo(e.target.value)}
            rows={2}
            placeholder={start === "tuning" ? "올해 바뀐 점 (예: 예산 3억 → 4억, 대상 확대)" : "떠오르는 메모 몇 줄 (비워도 돼요)"}
            className="rounded-lg border border-slate-200 px-2.5 py-1.5 text-[12px] resize-none"
          />
        </div>

        {error && <div className="mt-2 text-[11.5px] text-rose-600">{error}</div>}

        <div className="mt-4 flex items-center justify-between">
          <button type="button" onClick={onClose} className="text-[11.5px] text-slate-500 hover:text-slate-800 cursor-pointer">
            그냥 둘러볼게요
          </button>
          <button
            type="button"
            data-testid="start-begin"
            disabled={busy}
            onClick={() => void begin()}
            className="h-8 px-4 rounded-lg bg-[var(--vds-accent)] hover:bg-[var(--vds-accent-hover)] text-white text-[12px] font-semibold cursor-pointer disabled:opacity-50"
          >
            {busy ? "준비 중…" : "이걸로 시작"}
          </button>
        </div>
      </div>
    </div>
  );
};

const YesNo: React.FC<{ label: string; value: boolean; onChange: (v: boolean) => void; testId: string }> = ({ label, value, onChange, testId }) => (
  <div className="flex items-center justify-between gap-2" data-testid={testId}>
    <span>{label}</span>
    <span className="inline-flex rounded-md border border-slate-200 overflow-hidden text-[11px]">
      {[true, false].map((v) => (
        <button
          key={String(v)}
          type="button"
          aria-pressed={value === v}
          onClick={() => onChange(v)}
          className={`px-2.5 h-6 cursor-pointer ${value === v ? "bg-slate-900 text-white" : "bg-white text-slate-600 hover:bg-slate-50"}`}
        >
          {v ? "예" : "아니오"}
        </button>
      ))}
    </span>
  </div>
);
