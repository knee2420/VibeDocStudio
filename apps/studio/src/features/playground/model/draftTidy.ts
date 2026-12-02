import { create } from "zustand";

/**
 * N8 넛지 (계획하는 자아 돕기) — 시작만 하고 쌓이는 초안 정리.
 *
 * - 7일 넘게 안 고친 초안은 흐리게 보여 주고 "이어서 쓰기 / 보관"을 띄운다.
 * - 기본값은 삭제가 아니라 보관(언제든 꺼낼 수 있음) — 손실 회피를 건드리지 않는다.
 * - 마감은 원하는 사람만 스스로 건다(자기 결박 · 율리시스의 돛대). 강요하지 않는다.
 * 보관 · 마감은 이 브라우저에만 저장한다 (서버 문서는 그대로).
 */
export const STALE_DAYS = 7;
const KEY = "vds.playground.tidy.v1";

interface TidyData {
  archived: string[];
  /** docId → 마감 ISO 날짜 */
  deadlines: Record<string, string>;
}

function load(): TidyData {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) ?? "{}") as Partial<TidyData>;
    return { archived: raw.archived ?? [], deadlines: raw.deadlines ?? {} };
  } catch {
    return { archived: [], deadlines: {} };
  }
}

function save(data: TidyData) {
  try {
    localStorage.setItem(KEY, JSON.stringify(data));
  } catch {
    /* noop */
  }
}

interface DraftTidyState extends TidyData {
  archive: (docIds: string[]) => void;
  unarchive: (docId: string) => void;
  setDeadline: (docId: string, iso: string | null) => void;
}

export const useDraftTidyStore = create<DraftTidyState>((set, get) => ({
  ...load(),
  archive: (docIds) => {
    const archived = [...new Set([...get().archived, ...docIds])];
    set({ archived });
    save({ archived, deadlines: get().deadlines });
  },
  unarchive: (docId) => {
    const archived = get().archived.filter((id) => id !== docId);
    set({ archived });
    save({ archived, deadlines: get().deadlines });
  },
  setDeadline: (docId, iso) => {
    const deadlines = { ...get().deadlines };
    if (iso) deadlines[docId] = iso;
    else delete deadlines[docId];
    set({ deadlines });
    save({ archived: get().archived, deadlines });
  },
}));

export function isStaleDraft(updatedAt: string | undefined, now = Date.now()): boolean {
  if (!updatedAt) return false;
  const t = new Date(updatedAt).getTime();
  return Number.isFinite(t) && now - t > STALE_DAYS * 24 * 60 * 60 * 1000;
}

/** "D-3" · "오늘 마감" · "2일 지남" */
export function deadlineLabel(iso: string, now = Date.now()): { text: string; overdue: boolean } {
  const day = 24 * 60 * 60 * 1000;
  const diff = Math.ceil((new Date(iso).getTime() - now) / day);
  if (diff > 0) return { text: `마감 D-${diff}`, overdue: false };
  if (diff === 0) return { text: "오늘 마감", overdue: false };
  return { text: `${-diff}일 지남`, overdue: true };
}
