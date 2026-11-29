/**
 * 볼트 지식 덱 — 분석을 요청한 디렉토리 안의 `<이름>.kdeck/` 폴더 (서버 `/api/knowledge/vault/*`).
 *
 * - 목록 · 상태: 볼트를 스캔한 결과 (덱 폴더 위치 · 원본 · 사용 ON/OFF · 원본 없음 · 원본 바뀜).
 * - 원본 → 덱 연결: 탐색기 배지 · PDF 뷰어 툴바 토글이 읽는다.
 * - 스킬: 사용자가 `/지식덱` 으로 켰을 때만 덱을 Composer 에 첨부한다 (`kind="deck"` → 서버가
 *   `knowledge.*` 도구와 탐색 절차를 켠다). 켜지 않으면 덱은 쓰이지 않는다.
 */
import type { AiAction, ContextProvider, ContextRef } from "@vibe/ai-kernel";
import { createStore, type StoreApi } from "zustand/vanilla";

export const DECK_CONTEXT_KIND = "deck";
export const KDECK_SUFFIX = ".kdeck";
export const DECK_SKILL_ACTION_ID = "skill.knowledge-deck";

export interface VaultDeckSource {
  readonly path: string;
  readonly exists: boolean;
  readonly changed: boolean;
}

export interface VaultDeckStageDetail {
  readonly batches?: number;
  readonly done?: number;
  readonly cards?: number;
  readonly segments?: number;
  readonly cached?: number;
  readonly failedBatches?: number;
  readonly visionDone?: number;
  readonly visionTotal?: number;
  readonly sections?: number;
  readonly fileCount?: number;
  readonly elapsedSeconds?: number;
}

export interface VaultDeckView {
  readonly id: string;
  readonly title: string;
  readonly vaultDir: string;
  readonly sourceVaultPaths: readonly string[];
  readonly sources: readonly VaultDeckSource[];
  readonly status: string;
  readonly progress: number;
  readonly stage?: string;
  readonly stageDetail?: VaultDeckStageDetail;
  readonly depth: string;
  readonly isChecked: boolean;
  readonly usable: boolean;
  readonly stale: boolean;
  readonly missingSource: boolean;
  readonly builtAt?: string;
  readonly jobId?: string;
  readonly error?: string;
  readonly selectedSections?: readonly string[];
  readonly stat?: {
    readonly sectionsCount?: number;
    readonly cardsCount?: number;
    readonly tablesCount?: number;
    readonly figuresCount?: number;
  };
}

export interface KnowledgeDeckState {
  readonly decks: readonly VaultDeckView[];
  readonly loaded: boolean;
  readonly error: string | null;
  /** 스킬이 켜져 있으면 이번 대화의 메시지마다 관련 덱을 첨부한다 */
  readonly skillOn: boolean;
  /** 스킬 칩에서 이번 대화만 뺀 덱 */
  readonly skillExcluded: readonly string[];
}

export interface KnowledgeDeckApi {
  scan(): Promise<VaultDeckView[]>;
  promote(paths: readonly string[], opts?: { title?: string; depth?: "structural" | "enriched" }): Promise<VaultDeckView>;
  setEnabled(deckId: string, enabled: boolean): Promise<VaultDeckView>;
  reindex(deckId: string, opts?: { depth?: "structural" | "enriched" }): Promise<VaultDeckView>;
  remove(deckId: string): Promise<void>;
  cancelJob?(jobId: string): Promise<void>;
}

export function createKnowledgeDeckApi(opts: {
  readonly apiBaseUrl?: string;
  readonly vaultId: string;
  readonly fetchFn?: typeof fetch;
}): KnowledgeDeckApi {
  const apiRoot = `${(opts.apiBaseUrl ?? "").replace(/\/$/, "")}/api/knowledge`;
  const base = `${apiRoot}/vault/${encodeURIComponent(opts.vaultId)}`;
  const doFetch = opts.fetchFn ?? ((...args: Parameters<typeof fetch>) => fetch(...args));
  const call = async <T>(path: string, init?: RequestInit): Promise<T> => {
    const res = await doFetch(`${base}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    });
    const body = (await res.json().catch(() => ({}))) as Record<string, unknown>;
    if (!res.ok) throw new Error(String(body.detail ?? body.message ?? `지식 덱 API 오류 ${res.status}`));
    return body as T;
  };
  return {
    scan: async () => (await call<{ decks: VaultDeckView[] }>("/decks")).decks ?? [],
    promote: async (paths, o) =>
      (
        await call<{ deck: VaultDeckView }>("/promote", {
          method: "POST",
          body: JSON.stringify({ sourcePaths: paths, title: o?.title ?? "", depth: o?.depth ?? "structural" }),
        })
      ).deck,
    setEnabled: (deckId, enabled) =>
      call<VaultDeckView>(`/decks/${encodeURIComponent(deckId)}/enabled`, { method: "POST", body: JSON.stringify({ enabled }) }),
    reindex: async (deckId, o) =>
      (
        await call<{ deck: VaultDeckView }>(`/decks/${encodeURIComponent(deckId)}/reindex`, {
          method: "POST",
          body: JSON.stringify(o?.depth ? { depth: o.depth } : {}),
        })
      ).deck,
    remove: async (deckId) => {
      await call(`/decks/${encodeURIComponent(deckId)}`, { method: "DELETE" });
    },
    cancelJob: async (jobId) => {
      const res = await doFetch(`${apiRoot}/jobs/${encodeURIComponent(jobId)}/cancel`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
      });
      if (!res.ok) {
        const body = (await res.json().catch(() => ({}))) as Record<string, unknown>;
        throw new Error(String(body.detail ?? body.message ?? `지식 덱 취소 오류 ${res.status}`));
      }
    },
  };
}

// --- 순수 규칙 ---------------------------------------------------------------------------------

const norm = (p: string) => p.replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");

/** `a/b.kdeck/...` 처럼 덱 폴더(또는 그 안)인지 */
export function isKdeckPath(path: string): boolean {
  return norm(path)
    .split("/")
    .some((seg) => seg.toLowerCase().endsWith(KDECK_SUFFIX));
}

/** 경로가 원본이거나 원본 폴더 안이거나, 반대로 원본을 품은 폴더인지 */
function related(path: string, source: string): boolean {
  const p = norm(path);
  const s = norm(source);
  if (!p || !s) return false;
  return p === s || p.startsWith(`${s}/`) || s.startsWith(`${p}/`);
}

/** 원본 파일 · 폴더에 연결된 덱 (탐색기 배지 · PDF 뷰어 토글) — 정확히 그 원본이 먼저 */
export function decksForSource(decks: readonly VaultDeckView[], path: string): VaultDeckView[] {
  const p = norm(path);
  const exact = decks.filter((d) => d.sourceVaultPaths.some((s) => norm(s) === p));
  const inside = decks.filter((d) => !exact.includes(d) && d.sourceVaultPaths.some((s) => p.startsWith(`${norm(s)}/`)));
  return [...exact, ...inside];
}

/** 덱 폴더 경로 → 그 덱 */
export function deckOfFolder(decks: readonly VaultDeckView[], path: string): VaultDeckView | null {
  const p = norm(path);
  return decks.find((d) => norm(d.vaultDir) === p) ?? null;
}

/**
 * 스킬이 쓸 덱 고르기 — 사용 ON 이고 색인된 덱 중, 지금 보고 · 고른 자료와 이어진 덱.
 * 이어진 덱이 없으면 ON 덱 전부(최대 `limit`). 칩에서 뺀 덱은 제외.
 */
export function pickSkillDecks(
  decks: readonly VaultDeckView[],
  focusPaths: readonly string[],
  excluded: readonly string[] = [],
  limit = 4
): { decks: VaultDeckView[]; matched: boolean } {
  const usable = decks.filter((d) => d.isChecked && d.usable && !excluded.includes(d.id));
  const focus = focusPaths.map(norm).filter(Boolean);
  const hit = usable.filter((d) => focus.some((f) => d.sourceVaultPaths.some((s) => related(f, s)) || related(f, d.vaultDir)));
  if (hit.length) return { decks: hit.slice(0, limit), matched: true };
  return { decks: usable.slice(0, limit), matched: false };
}

export const DECK_STAGE_LABELS: Record<string, string> = {
  start: "준비",
  queued: "대기 중",
  ingest: "수집·계층",
  segment: "조각 분할",
  enrich: "LLM 보강",
  assemble: "덱 조립",
  synthesize: "전체 종합",
  quality: "품질 검증",
  vision: "그림 비전",
  write: "산출물 저장",
  done: "완료",
  cancelled: "취소됨",
  failed: "실패",
};

function formatElapsed(seconds: number | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 1) return "";
  const s = Math.round(seconds);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return rem ? `${m}m ${rem}s` : `${m}m`;
}

/** 색인 단계와 실시간 카운터(배치·카드·비전·경과시간)를 한 줄로 요약한다. */
export function formatDeckStage(stage?: string, detail?: VaultDeckStageDetail): string {
  const label = stage ? DECK_STAGE_LABELS[stage] ?? stage : "색인 중";
  if (!detail) return label;
  const parts: string[] = [label];
  if (stage === "enrich" && detail.batches != null) {
    parts.push(`배치 ${detail.done ?? 0}/${detail.batches}`);
    if (detail.cards != null) {
      parts.push(detail.segments != null ? `카드 ${detail.cards}/${detail.segments}` : `카드 ${detail.cards}`);
    }
    if (detail.failedBatches && detail.failedBatches > 0) {
      parts.push(`실패 ${detail.failedBatches}`);
    }
  } else if (stage === "vision" && detail.visionTotal != null) {
    parts.push(`${detail.visionDone ?? 0}/${detail.visionTotal}`);
  } else if (stage === "ingest" && detail.fileCount != null) {
    parts.push(`파일 ${detail.fileCount}`);
  } else if (stage === "segment" && detail.segments != null) {
    parts.push(`${detail.segments}조각`);
  } else if (stage === "synthesize" && detail.sections != null) {
    parts.push(`${detail.sections}섹션`);
  }
  const elapsed = formatElapsed(detail.elapsedSeconds);
  if (elapsed) parts.push(elapsed);
  return parts.join(" · ");
}

export function deckSummary(deck: VaultDeckView): string {
  const st = deck.stat ?? {};
  return `${st.sectionsCount ?? 0}섹션 · ${st.cardsCount ?? 0}카드 · 표 ${st.tablesCount ?? 0} · 그림 ${st.figuresCount ?? 0}`;
}

/** 덱 첨부 — 본문(섹션 지도)은 서버가 채운다. 표식 줄만 보낸다. */
export function deckContextRef(deck: VaultDeckView): ContextRef {
  const sections = deck.selectedSections ?? [];
  return {
    kind: DECK_CONTEXT_KIND,
    id: deck.id,
    label: `지식 덱: ${deck.title}`,
    content: [
      `(지식 덱 ${deck.id} — 섹션 지도는 서버가 채운다)`,
      `원본: ${deck.sourceVaultPaths.join(", ")}`,
      deck.builtAt ? `builtAt: ${deck.builtAt}` : "",
      sections.length ? `sections: ${sections.join(", ")}` : "",
    ]
      .filter(Boolean)
      .join("\n"),
    hint: deckSummary(deck),
    access: "read",
    role: "reference",
    meta: { path: deck.vaultDir, entityKind: "deck" },
  };
}

// --- 컨트롤러 (상태 + API) ----------------------------------------------------------------------

export interface KnowledgeDeckController {
  readonly store: StoreApi<KnowledgeDeckState>;
  refresh(): Promise<void>;
  promote(paths: readonly string[], opts?: { title?: string; depth?: "structural" | "enriched" }): Promise<VaultDeckView | null>;
  setEnabled(deckId: string, enabled: boolean): Promise<void>;
  reindex(deckId: string, opts?: { depth?: "structural" | "enriched" }): Promise<void>;
  cancel(deckId: string): Promise<void>;
  remove(deckId: string): Promise<void>;
  setSkill(on: boolean): void;
  exclude(deckId: string, excluded?: boolean): void;
  /** 스킬이 지금 첨부할 덱 */
  skillDecks(focusPaths: readonly string[]): { decks: VaultDeckView[]; matched: boolean };
  dispose(): void;
}

export function createKnowledgeDeckController(opts: {
  readonly api: KnowledgeDeckApi;
  readonly pushLog?: (level: "info" | "ok" | "warn", message: string) => void;
  /** 색인 중인 덱이 있을 때 다시 스캔하는 간격 (ms) */
  readonly pollMs?: number;
  readonly setTimer?: (fn: () => void, ms: number) => unknown;
  readonly clearTimer?: (handle: unknown) => void;
}): KnowledgeDeckController {
  const store = createStore<KnowledgeDeckState>(() => ({
    decks: [],
    loaded: false,
    error: null,
    skillOn: false,
    skillExcluded: [],
  }));
  const log = opts.pushLog ?? (() => undefined);
  const setTimer = opts.setTimer ?? ((fn: () => void, ms: number) => setTimeout(fn, ms));
  const clearTimer = opts.clearTimer ?? ((h: unknown) => clearTimeout(h as ReturnType<typeof setTimeout>));
  let timer: unknown = null;
  let disposed = false;
  const lastProgressSig = new Map<string, string>();

  const indexing = (decks: readonly VaultDeckView[]) => decks.some((d) => d.status === "queued" || d.status === "indexing");
  const schedule = () => {
    if (disposed || timer !== null || !indexing(store.getState().decks)) return;
    timer = setTimer(() => {
      timer = null;
      void refresh();
    }, opts.pollMs ?? 1200);
  };
  const upsert = (deck: VaultDeckView) => {
    const rest = store.getState().decks.filter((d) => d.id !== deck.id);
    store.setState({ decks: [deck, ...rest] });
    schedule();
  };

  async function refresh(): Promise<void> {
    try {
      const prevById = new Map(store.getState().decks.map((d) => [d.id, d]));
      const decks = await opts.api.scan();
      if (disposed) return;
      for (const d of decks) {
        const prev = prevById.get(d.id);
        const isRunning = d.status === "queued" || d.status === "indexing";
        if (isRunning && d.stage) {
          const det = d.stageDetail;
          const sig = `${d.stage}|${det?.done ?? ""}|${det?.batches ?? ""}|${det?.visionDone ?? ""}|${det?.visionTotal ?? ""}`;
          if (sig !== lastProgressSig.get(d.id)) {
            lastProgressSig.set(d.id, sig);
            log("info", `지식 덱 색인 [${d.progress ?? 0}%] ${d.title} — ${formatDeckStage(d.stage, det)}`);
          }
        } else {
          lastProgressSig.delete(d.id);
        }
        if (prev && (prev.status === "queued" || prev.status === "indexing") && !isRunning) {
          if (d.stage === "cancelled" || d.status === "cancelled") {
            log("warn", `지식 덱 색인 취소됨: ${d.title}`);
          } else if (d.status === "ready") {
            log("ok", `지식 덱 색인 완료: ${d.title} (${deckSummary(d)})`);
          } else if (d.status === "error" || d.status === "failed") {
            log("warn", `지식 덱 색인 실패: ${d.title}${d.error ? ` — ${d.error}` : ""}`);
          }
        }
      }
      store.setState({ decks, loaded: true, error: null });
      schedule();
    } catch (err) {
      store.setState({ loaded: true, error: err instanceof Error ? err.message : String(err) });
    }
  }

  return {
    store,
    refresh,
    async promote(paths, o) {
      try {
        const deck = await opts.api.promote(paths, o);
        upsert(deck);
        log("ok", `지식 덱 색인 시작: ${deck.vaultDir}`);
        return deck;
      } catch (err) {
        log("warn", `지식 덱을 만들지 못했습니다: ${err instanceof Error ? err.message : String(err)}`);
        return null;
      }
    },
    async setEnabled(deckId, enabled) {
      // 화면은 바로 바꾸고, 실패하면 다시 스캔해 맞춘다
      store.setState({ decks: store.getState().decks.map((d) => (d.id === deckId ? { ...d, isChecked: enabled } : d)) });
      try {
        upsert(await opts.api.setEnabled(deckId, enabled));
      } catch (err) {
        log("warn", `지식 덱 사용 설정 실패: ${err instanceof Error ? err.message : String(err)}`);
        await refresh();
      }
    },
    async reindex(deckId, o) {
      try {
        upsert(await opts.api.reindex(deckId, o));
        log("info", `지식 덱 재색인 시작 (${o?.depth === "enriched" ? "심층 LLM" : "구조"})`);
      } catch (err) {
        log("warn", `재색인 실패: ${err instanceof Error ? err.message : String(err)}`);
      }
    },
    async cancel(deckId) {
      const deck = store.getState().decks.find((d) => d.id === deckId);
      if (!deck?.jobId || !opts.api.cancelJob) return;
      try {
        await opts.api.cancelJob(deck.jobId);
        log("info", `지식 덱 색인 중지 요청: ${deck.title}`);
        await refresh();
      } catch (err) {
        log("warn", `지식 덱 중지 실패: ${err instanceof Error ? err.message : String(err)}`);
      }
    },
    async remove(deckId) {
      try {
        await opts.api.remove(deckId);
        store.setState({ decks: store.getState().decks.filter((d) => d.id !== deckId) });
      } catch (err) {
        log("warn", `지식 덱 삭제 실패: ${err instanceof Error ? err.message : String(err)}`);
      }
    },
    setSkill(on) {
      store.setState({ skillOn: on, skillExcluded: on ? store.getState().skillExcluded : [] });
    },
    exclude(deckId, excluded = true) {
      const cur = store.getState().skillExcluded.filter((x) => x !== deckId);
      store.setState({ skillExcluded: excluded ? [...cur, deckId] : cur });
    },
    skillDecks(focusPaths) {
      const s = store.getState();
      return pickSkillDecks(s.decks, focusPaths, s.skillExcluded);
    },
    dispose() {
      disposed = true;
      if (timer !== null) clearTimer(timer);
      timer = null;
    },
  };
}

/** `/지식덱` — 지식 덱 분석 스킬 켜기 · 끄기 (지시문을 넣지 않는다) */
export function knowledgeDeckSkillAction(decks: KnowledgeDeckController): AiAction {
  return {
    id: DECK_SKILL_ACTION_ID,
    label: "지식덱 — 지식 덱 심층 분석 켜기/끄기",
    description: "켜 두면 열어 둔 자료의 지식 덱(목차 · 카드 · 표 · 교차 링크)으로 답한다",
    icon: "brain",
    instruction: "지식 덱 심층 분석",
    surfaces: ["composer"],
    group: "skill",
    run: () => decks.setSkill(!decks.store.getState().skillOn),
  };
}

/** 스킬이 켜졌을 때만 관련 덱을 자동 첨부하는 문맥 제공자 */
export function knowledgeDeckContextProvider(
  decks: KnowledgeDeckController,
  focusPaths: () => readonly string[]
): ContextProvider {
  return {
    id: "knowledge-deck-skill",
    label: "지식 덱 (스킬)",
    auto: true,
    current: () => {
      if (!decks.store.getState().skillOn) return [];
      return decks.skillDecks(focusPaths()).decks.map(deckContextRef);
    },
    search: (q) => {
      const query = q.trim().toLowerCase();
      return decks.store
        .getState()
        .decks.filter((d) => d.usable && (!query || d.title.toLowerCase().includes(query) || d.vaultDir.toLowerCase().includes(query)))
        .slice(0, 6)
        .map(deckContextRef);
    },
  };
}
