/**
 * 통합 리소스 페어 하이라이트 & 점프 버스.
 *
 * `.outline`, `.md`, `.vdoc`, 채팅 어디에서든 `<<resource: 대상 위치 | 인용 본문>>` 을 클릭하면
 * 1) 대상 파일(또는 웹 URL 의 `.ref` 스냅샷)을 같은 Chrome 스타일 페어 탭 그룹으로 열고,
 * 2) 열린 뷰어(`.pdf`, `.md`, `.outline`, `.vdoc`, `.ref`, `.png`, `.csv`, 코드)에
 *    정확한 위치·인용문 하이라이트 요청을 전달한다 (마운트 전이면 TTL 큐에 보관).
 */
import { parseRefJson } from "@vibe/ref-canvas/core";
import {
  basename,
  isClipBundlePath,
  normalizeVaultPath,
  resolveSourcesFolderForPath,
  type VaultPort,
} from "@vibe/vault-core";
import {
  allocateUniqueClipBundlePath,
  findCachedWebClipInVault,
  fromVaultUri,
  writeWebClipBundle,
} from "@vibe/vault-formats";
import { parseResourceTag, type ParsedResourceTag } from "@vibe/vdoc-schema";

import {
  createOfflineFallbackClipBundle,
  saveScrapedWebClipToVault,
  scrapeWebClipFromApi,
} from "./clipClient";

export interface ResourceHighlightRequest {
  readonly id: string;
  readonly targetPath: string;
  readonly sourceUrl?: string;
  readonly page?: number;
  readonly lines?: readonly [number, number];
  readonly bbox?: readonly [number, number, number, number];
  readonly nodeId?: string;
  readonly slotId?: string;
  readonly blockId?: string;
  readonly heading?: string;
  readonly quoteText?: string;
  readonly label?: string;
  readonly createdAt: number;
}

type HighlightListener = (req: ResourceHighlightRequest | null) => void;

const listeners = new Map<string, Set<HighlightListener>>();
const activeHighlights = new Map<string, ResourceHighlightRequest>();
const pendingHighlights = new Map<string, { req: ResourceHighlightRequest; expiresAt: number }>();
const PENDING_TTL_MS = 6000;
let seq = 0;

export function requestResourceHighlight(
  input: Omit<ResourceHighlightRequest, "id" | "createdAt">
): ResourceHighlightRequest {
  seq += 1;
  const normPath = normalizeVaultPath(input.targetPath);
  const req: ResourceHighlightRequest = {
    ...input,
    targetPath: normPath,
    id: `rh-${seq}-${Date.now()}`,
    createdAt: Date.now(),
  };
  activeHighlights.set(normPath, req);

  const subs = listeners.get(normPath);
  if (subs && subs.size > 0) {
    for (const fn of subs) fn(req);
  } else {
    pendingHighlights.set(normPath, { req, expiresAt: Date.now() + PENDING_TTL_MS });
  }
  return req;
}

export function clearResourceHighlight(targetPath: string): void {
  const normPath = normalizeVaultPath(targetPath);
  activeHighlights.delete(normPath);
  pendingHighlights.delete(normPath);
  const subs = listeners.get(normPath);
  if (subs) {
    for (const fn of subs) fn(null);
  }
}

export function getActiveResourceHighlight(targetPath: string): ResourceHighlightRequest | null {
  return activeHighlights.get(normalizeVaultPath(targetPath)) ?? null;
}

export function subscribeResourceHighlight(
  targetPath: string,
  listener: HighlightListener
): () => void {
  const normPath = normalizeVaultPath(targetPath);
  let set = listeners.get(normPath);
  if (!set) {
    set = new Set();
    listeners.set(normPath, set);
  }
  set.add(listener);

  const pending = pendingHighlights.get(normPath);
  if (pending) {
    pendingHighlights.delete(normPath);
    if (pending.expiresAt >= Date.now()) {
      queueMicrotask(() => listener(pending.req));
    }
  } else {
    const existing = activeHighlights.get(normPath);
    if (existing && Date.now() - existing.createdAt < 12000) {
      queueMicrotask(() => listener(existing));
    }
  }

  return () => {
    set?.delete(listener);
    if (set && set.size === 0) listeners.delete(normPath);
  };
}

/** Chrome Text Fragment URL (`url#:~:text=...`) 생성 — 외부 브라우저에서 문구 하이라이트 점프. */
export function buildTextFragmentUrl(url: string, quoteText?: string): string {
  const cleanUrl = url.split("#")[0];
  const quote = (quoteText ?? "").replace(/\s+/g, " ").trim();
  if (!quote) return url;
  // 너무 길면 앞 80자 중심으로 텍스트 프래그먼트 생성
  const snippet = quote.length > 90 ? quote.slice(0, 90).trim() : quote;
  return `${cleanUrl}#:~:text=${encodeURIComponent(snippet)}`;
}

function normalizeUrlForMatch(raw: string): string {
  return raw.trim().replace(/^https?:\/\//i, "").replace(/\/+$/, "").toLowerCase();
}

/** 볼트 안의 `.ref` 파일 중 `source.sourceUrl` 이 일치하는 캐시 스냅샷을 찾는다. */
export function findCachedWebRefInVault(vault: VaultPort, url: string): string | null {
  const needle = normalizeUrlForMatch(url);
  if (!needle) return null;
  for (const node of vault.listAll()) {
    if (node.kind !== "file" || node.extension !== "ref") continue;
    if (vault.isLoaded && !vault.isLoaded(node.path)) continue;
    try {
      const raw = vault.read(node.path);
      if (!raw.toLowerCase().includes(needle.slice(0, Math.min(needle.length, 32)))) continue;
      const doc = parseRefJson(raw, node.stem);
      const docUrl = doc.source.sourceUrl || doc.article?.url || "";
      if (docUrl && normalizeUrlForMatch(docUrl) === needle) {
        return node.path;
      }
    } catch {
      // Ignore malformed ref files
    }
  }
  return null;
}

function slugifyUrlForCache(url: string): string {
  try {
    const u = new URL(url);
    const raw = `${u.hostname}_${u.pathname}_${u.search}`
      .replace(/[^a-zA-Z0-9가-힣_-]+/g, "_")
      .replace(/_+/g, "_")
      .replace(/^_|_$/g, "")
      .slice(0, 64);
    return raw || "web-resource";
  } catch {
    return "web-resource";
  }
}

/** 볼트 파일 및 `.vclip/` 번들 경로 해석 (`vault://`, 정확 경로, 같은 폴더, `sources/`·`resources/`, 파일명/stem 일치). */
export function resolveResourceVaultPath(
  vault: VaultPort,
  rawTarget: string,
  fromPath?: string
): string | null {
  const trimmed = rawTarget.trim();
  if (!trimmed) return null;
  const fromUri = fromVaultUri(trimmed);
  const candidate = normalizeVaultPath(fromUri ?? trimmed);
  if (vault.exists(candidate)) return candidate;

  if (fromPath) {
    const dir = fromPath.includes("/") ? fromPath.slice(0, fromPath.lastIndexOf("/")) : "";
    if (dir) {
      const sibling = normalizeVaultPath(`${dir}/${candidate}`);
      if (vault.exists(sibling)) return sibling;
      const inSources = normalizeVaultPath(`${dir}/sources/${candidate}`);
      if (vault.exists(inSources)) return inSources;
      const inResources = normalizeVaultPath(`${dir}/resources/${candidate}`);
      if (vault.exists(inResources)) return inResources;
    }
  }

  const needle = candidate.toLowerCase();
  const baseNeedle = basename(candidate).toLowerCase();
  const matches = vault
    .listAll()
    .filter((n) => {
      if (n.kind !== "file" && !isClipBundlePath(n.path)) return false;
      const p = n.path.toLowerCase();
      const b = basename(n.path).toLowerCase();
      const noExt = b.replace(/\.[^.]+$/, "");
      return (
        p === needle ||
        p.endsWith(`/${needle}`) ||
        b === baseNeedle ||
        noExt === baseNeedle
      );
    })
    .sort((a, b) => a.path.length - b.path.length);

  return matches[0]?.path ?? null;
}

export interface OpenResourceInPairOptions {
  readonly vault: VaultPort;
  readonly sourcePath?: string;
  readonly openInPair: (targetPath: string) => void;
}

/**
 * `<<resource: ...>>` 원문 토큰(또는 파싱 결과)을 받아 페어 탭으로 열고 정확히 해당 위치를 하이라이트한다.
 */
export function openResourceTagInPair(
  rawOrParsed: string | ParsedResourceTag,
  options: OpenResourceInPairOptions
): boolean {
  const parsed =
    typeof rawOrParsed === "string" ? parseResourceTag(rawOrParsed) : rawOrParsed;
  if (!parsed) return false;

  const { vault, sourcePath, openInPair } = options;

  if (parsed.isWebUrl) {
    // 1순위: `.vclip/` 웹 스크랩 번들 (사실 근거 1급 리소스)
    const existingClip = findCachedWebClipInVault(vault, parsed.target);
    if (existingClip) {
      requestResourceHighlight({
        targetPath: existingClip,
        sourceUrl: parsed.target,
        page: parsed.page,
        bbox: parsed.bbox,
        blockId: parsed.blockId,
        quoteText: parsed.quote,
        label: parsed.label,
      });
      openInPair(existingClip);
      return true;
    }

    // 2순위(하위 호환): 기존 볼트에 저장된 레거시 웹 `.ref` 스냅샷
    const existingRef = findCachedWebRefInVault(vault, parsed.target);
    if (existingRef) {
      requestResourceHighlight({
        targetPath: existingRef,
        sourceUrl: parsed.target,
        page: parsed.page,
        bbox: parsed.bbox,
        blockId: parsed.blockId,
        quoteText: parsed.quote,
        label: parsed.label,
      });
      openInPair(existingRef);
      return true;
    }

    // 신규 웹 URL 리소스: `.ref` 를 오염시키지 않고 옵시디언 방식 동레이어 `sources/<slug>.vclip/` 번들 생성
    const sourcesFolder = sourcePath
      ? resolveSourcesFolderForPath(sourcePath)
      : ".vibedoc/web-cache";
    if (sourcesFolder && !vault.exists(sourcesFolder)) {
      vault.createFolder(sourcesFolder);
    }
    const bundlePath = allocateUniqueClipBundlePath(
      vault,
      sourcesFolder,
      parsed.label || slugifyUrlForCache(parsed.target)
    );
    const placeholder = createOfflineFallbackClipBundle(parsed.target, {
      title: parsed.label || undefined,
      snippet: parsed.quote,
      reason: "웹 스크랩 본문(content.md)을 백엔드 API(:8090)로 수집 중입니다...",
      mode: "content",
      sourceMethod: "user-url",
    });
    writeWebClipBundle(vault, bundlePath, placeholder);

    requestResourceHighlight({
      targetPath: bundlePath,
      sourceUrl: parsed.target,
      page: parsed.page,
      bbox: parsed.bbox,
      blockId: parsed.blockId,
      quoteText: parsed.quote,
      label: parsed.label,
    });
    openInPair(bundlePath);

    void scrapeWebClipFromApi({
      url: parsed.target,
      mode: "content",
      title: parsed.label,
      sourceMethod: "user-url",
      snippet: parsed.quote,
      clipId: placeholder.meta.clipId,
    })
      .then((scraped) => saveScrapedWebClipToVault(vault, bundlePath, scraped))
      .then(() => {
        requestResourceHighlight({
          targetPath: bundlePath,
          sourceUrl: parsed.target,
          page: parsed.page,
          bbox: parsed.bbox,
          blockId: parsed.blockId,
          quoteText: parsed.quote,
          label: parsed.label,
        });
      })
      .catch((err: unknown) => {
        const msg = err instanceof Error ? err.message : String(err ?? "");
        const fallback = createOfflineFallbackClipBundle(parsed.target, {
          title: parsed.label || undefined,
          snippet: parsed.quote,
          reason: `자동 수집 불가 (${msg || "안티봇/오프라인"}). '편집 · 붙여넣기'로 본문을 보강하거나 '원본 하이라이트'를 이용하세요.`,
          mode: "content",
          sourceMethod: "user-url",
          clipId: placeholder.meta.clipId,
        });
        writeWebClipBundle(vault, bundlePath, fallback);
        requestResourceHighlight({
          targetPath: bundlePath,
          sourceUrl: parsed.target,
          page: parsed.page,
          bbox: parsed.bbox,
          blockId: parsed.blockId,
          quoteText: parsed.quote,
          label: parsed.label,
        });
      });

    return true;
  }

  const resolvedPath = resolveResourceVaultPath(vault, parsed.target, sourcePath);
  if (!resolvedPath) return false;

  requestResourceHighlight({
    targetPath: resolvedPath,
    page: parsed.page,
    lines: parsed.lines,
    bbox: parsed.bbox,
    nodeId: parsed.nodeId,
    slotId: parsed.slotId,
    blockId: parsed.blockId,
    heading: parsed.heading,
    quoteText: parsed.quote,
    label: parsed.label,
  });
  openInPair(resolvedPath);
  return true;
}

// --- 라이브 공동 분석 마킹(AI 마크 + 사용자 포인팅 마크) & 뷰어 상태 버스 ----------------------

export type ResourceMarkAuthor = "ai" | "user";
export type ResourceMarkTone = "evidence" | "warning" | "question" | "highlight" | "user";

export interface ResourceAnnotationMark {
  readonly id: string;
  readonly targetPath: string;
  readonly author: ResourceMarkAuthor;
  readonly index: number;
  readonly page?: number;
  /** 0..1000 normalized `[ymin, xmin, ymax, xmax]` */
  readonly bbox?: readonly [number, number, number, number];
  /** 0..1000 normalized `[y, x]` for click point markers */
  readonly point?: readonly [number, number];
  readonly quoteText?: string;
  readonly label: string;
  readonly note?: string;
  readonly tone: ResourceMarkTone;
  readonly markSetId?: string;
  readonly markSetTitle?: string;
  readonly group?: string;
  readonly cardId?: string;
  readonly cropDataUrl?: string;
  readonly createdAt: number;
}

export interface ResourceMarkSetInfo {
  readonly id: string;
  readonly title: string;
  readonly count: number;
}

export interface ResourceMarksSnapshot {
  readonly marks: readonly ResourceAnnotationMark[];
  readonly focusedMarkId: string | null;
  readonly activeMarkSetId?: string | null;
  readonly markSets?: readonly ResourceMarkSetInfo[];
}

export interface ResourceViewerSnapshot {
  readonly path: string;
  readonly kind: "pdf" | "image";
  readonly activePage?: number;
  readonly totalPages?: number;
  readonly updatedAt: number;
}

type MarksListener = (snapshot: ResourceMarksSnapshot) => void;
type AttachMarkListener = (mark: ResourceAnnotationMark, prompt?: string) => void;

const markStores = new Map<string, ResourceMarksSnapshot>();
const markListeners = new Map<string, Set<MarksListener>>();
const viewerStates = new Map<string, ResourceViewerSnapshot>();
let lastActiveViewerPath: string | null = null;
const attachMarkListeners = new Set<AttachMarkListener>();
let markSeq = 0;

interface VaultMarksSyncConfig {
  readonly vaultId: string;
  readonly apiBaseUrl?: string;
  readonly fetchFn?: typeof fetch;
}

let syncConfig: VaultMarksSyncConfig | null = null;
const hydratedPaths = new Set<string>();
const syncTimers = new Map<string, ReturnType<typeof setTimeout>>();

export function configureVaultMarksSync(config: VaultMarksSyncConfig | null): void {
  syncConfig = config;
  hydratedPaths.clear();
}

function summarizeMarkSets(marks: readonly ResourceAnnotationMark[]): ResourceMarkSetInfo[] {
  const byId = new Map<string, { title: string; count: number }>();
  for (const m of marks) {
    if (!m.markSetId) continue;
    const cur = byId.get(m.markSetId);
    if (cur) {
      cur.count += 1;
    } else {
      byId.set(m.markSetId, { title: m.markSetTitle || m.markSetId.replace(/^lens:/, ""), count: 1 });
    }
  }
  return Array.from(byId.entries()).map(([id, v]) => ({ id, title: v.title, count: v.count }));
}

function schedulePersistMarks(
  normPath: string,
  markSetId: string,
  title: string,
  marks: readonly ResourceAnnotationMark[],
  mode: "replace_set" | "replace" | "append" | "delete"
): void {
  if (!syncConfig || !syncConfig.vaultId) return;
  const cfg = syncConfig;
  const timerKey = `${normPath}::${markSetId}`;
  const prev = syncTimers.get(timerKey);
  if (prev) clearTimeout(prev);
  const handle = setTimeout(() => {
    syncTimers.delete(timerKey);
    const doFetch = cfg.fetchFn ?? fetch;
    const base = `${(cfg.apiBaseUrl ?? "").replace(/\/$/, "")}/api/vaults/${encodeURIComponent(cfg.vaultId)}/marks`;
    const payloadMarks = marks.map((m) => ({
      id: m.id,
      page: m.page,
      bbox: m.bbox ? [...m.bbox] : undefined,
      quote: m.quoteText,
      label: m.label,
      note: m.note,
      tone: m.tone,
      author: m.author,
      group: m.group,
      cardId: m.cardId,
      markSetId: m.markSetId ?? markSetId,
      markSetTitle: m.markSetTitle ?? title,
      createdAt: m.createdAt,
    }));
    void doFetch(base, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        targetPath: normPath,
        markSetId,
        title,
        mode,
        marks: payloadMarks,
      }),
    }).catch(() => undefined);
  }, 150);
  syncTimers.set(timerKey, handle);
}

export async function hydrateVaultResourceMarks(targetPath: string): Promise<void> {
  if (!syncConfig || !syncConfig.vaultId) return;
  const norm = normalizeVaultPath(targetPath);
  const hKey = `${syncConfig.vaultId}::${norm}`;
  if (hydratedPaths.has(hKey)) return;
  hydratedPaths.add(hKey);
  try {
    const doFetch = syncConfig.fetchFn ?? fetch;
    const base = `${(syncConfig.apiBaseUrl ?? "").replace(/\/$/, "")}/api/vaults/${encodeURIComponent(syncConfig.vaultId)}/marks?targetPath=${encodeURIComponent(norm)}`;
    const res = await doFetch(base);
    if (!res.ok) return;
    const body = (await res.json()) as {
      sets?: Array<{
        markSetId?: string;
        title?: string;
        marks?: Array<Record<string, unknown>>;
      }>;
    };
    const sets = Array.isArray(body?.sets) ? body.sets : [];
    if (sets.length === 0) return;
    const cur = getResourceMarksSnapshot(norm);
    const loaded: ResourceAnnotationMark[] = [];
    for (const st of sets) {
      const sid = typeof st.markSetId === "string" ? st.markSetId : "default";
      const stitle = typeof st.title === "string" ? st.title : sid;
      for (const raw of st.marks ?? []) {
        const rawBox = Array.isArray(raw.bbox) && raw.bbox.length === 4 ? raw.bbox.map(Number) : null;
        const bbox =
          rawBox && rawBox.every(Number.isFinite)
            ? ([rawBox[0], rawBox[1], rawBox[2], rawBox[3]] as const)
            : undefined;
        loaded.push({
          id: typeof raw.id === "string" && raw.id ? raw.id : `rmk-${++markSeq}`,
          targetPath: norm,
          author: raw.author === "user" ? "user" : "ai",
          index: 0,
          page: typeof raw.page === "number" ? raw.page : undefined,
          bbox,
          quoteText: typeof raw.quote === "string" ? raw.quote : undefined,
          label: typeof raw.label === "string" ? raw.label : "마크",
          note: typeof raw.note === "string" ? raw.note : undefined,
          tone:
            raw.tone === "warning" || raw.tone === "question" || raw.tone === "highlight" || raw.tone === "user"
              ? raw.tone
              : "evidence",
          markSetId: sid !== "default" ? sid : undefined,
          markSetTitle: sid !== "default" ? stitle : undefined,
          group: typeof raw.group === "string" ? raw.group : undefined,
          cardId: typeof raw.cardId === "string" ? raw.cardId : undefined,
          createdAt: typeof raw.createdAt === "number" ? raw.createdAt : Date.now(),
        });
      }
    }
    if (loaded.length === 0) return;
    const existingIds = new Set(cur.marks.map((m) => m.id));
    const merged = reindexMarks([...cur.marks, ...loaded.filter((m) => !existingIds.has(m.id))]);
    emitMarks(norm, {
      marks: merged,
      focusedMarkId: cur.focusedMarkId,
      activeMarkSetId: cur.activeMarkSetId ?? null,
      markSets: summarizeMarkSets(merged),
    });
  } catch {
    // 오프라인/모의 환경에서는 조용히 무시
  }
}

function reindexMarks(marks: readonly ResourceAnnotationMark[]): ResourceAnnotationMark[] {
  let aiIdx = 0;
  let userIdx = 0;
  return marks.map((m) => {
    const nextIdx = m.author === "ai" ? ++aiIdx : ++userIdx;
    return m.index === nextIdx ? m : { ...m, index: nextIdx };
  });
}

function emitMarks(normPath: string, snapshot: ResourceMarksSnapshot): void {
  const enriched: ResourceMarksSnapshot = {
    ...snapshot,
    activeMarkSetId: snapshot.activeMarkSetId ?? null,
    markSets: summarizeMarkSets(snapshot.marks),
  };
  markStores.set(normPath, enriched);
  const subs = markListeners.get(normPath);
  if (subs) {
    for (const fn of subs) fn(enriched);
  }
}

export function getResourceMarksSnapshot(targetPath: string): ResourceMarksSnapshot {
  const norm = normalizeVaultPath(targetPath);
  return markStores.get(norm) ?? { marks: [], focusedMarkId: null, activeMarkSetId: null, markSets: [] };
}

export function subscribeResourceMarks(targetPath: string, listener: MarksListener): () => void {
  const norm = normalizeVaultPath(targetPath);
  let set = markListeners.get(norm);
  if (!set) {
    set = new Set();
    markListeners.set(norm, set);
  }
  set.add(listener);
  listener(getResourceMarksSnapshot(norm));
  return () => {
    set?.delete(listener);
    if (set && set.size === 0) markListeners.delete(norm);
  };
}

export function setResourceMarks(
  targetPath: string,
  items: readonly Omit<ResourceAnnotationMark, "id" | "targetPath" | "index" | "createdAt">[],
  options: {
    readonly mode?: "replace" | "append" | "replace_set";
    readonly author?: ResourceMarkAuthor;
    readonly focusIndex?: number;
    readonly markSetId?: string;
    readonly title?: string;
  } = {}
): ResourceMarksSnapshot {
  const norm = normalizeVaultPath(targetPath);
  const cur = getResourceMarksSnapshot(norm);
  const author = options.author ?? "ai";
  const markSetId = options.markSetId?.trim() || undefined;
  const markSetTitle = options.title?.trim() || (markSetId ? markSetId.replace(/^lens:/, "") : undefined);
  const mode = options.mode ?? (markSetId ? "replace_set" : "replace");
  const now = Date.now();

  const preserved =
    mode === "replace_set" && markSetId
      ? cur.marks.filter((m) => m.markSetId !== markSetId)
      : mode === "replace"
      ? cur.marks.filter((m) => m.author !== author || Boolean(m.markSetId?.startsWith("lens:")))
      : [...cur.marks];

  const created: ResourceAnnotationMark[] = items.map((it) => ({
    ...it,
    id: `rmk-${++markSeq}-${now.toString(36)}`,
    targetPath: norm,
    author: it.author ?? author,
    markSetId: it.markSetId ?? markSetId,
    markSetTitle: it.markSetTitle ?? markSetTitle,
    index: 0,
    createdAt: now,
  }));

  const merged = reindexMarks([...preserved, ...created]);
  const focusPos = Math.max(1, options.focusIndex ?? 1) - 1;
  const focused = created[focusPos] ?? created[0] ?? null;
  const next: ResourceMarksSnapshot = {
    marks: merged,
    focusedMarkId: focused ? focused.id : cur.focusedMarkId,
    activeMarkSetId: markSetId ?? cur.activeMarkSetId ?? null,
    markSets: summarizeMarkSets(merged),
  };
  emitMarks(norm, next);
  const persistSetId = markSetId ?? "default";
  const persistMarks = merged.filter((m) => (m.markSetId ?? "default") === persistSetId);
  schedulePersistMarks(norm, persistSetId, markSetTitle ?? persistSetId, persistMarks, mode);
  return next;
}

export function setActiveResourceMarkSet(targetPath: string, markSetId: string | null): void {
  const norm = normalizeVaultPath(targetPath);
  const cur = getResourceMarksSnapshot(norm);
  const visible = markSetId ? cur.marks.filter((m) => m.markSetId === markSetId) : cur.marks;
  const nextFocus =
    cur.focusedMarkId && visible.some((m) => m.id === cur.focusedMarkId)
      ? cur.focusedMarkId
      : visible[0]?.id ?? null;
  emitMarks(norm, { ...cur, activeMarkSetId: markSetId, focusedMarkId: nextFocus });
}

export function stepResourceMarkFocus(targetPath: string, delta: 1 | -1): ResourceAnnotationMark | null {
  const norm = normalizeVaultPath(targetPath);
  const cur = getResourceMarksSnapshot(norm);
  const visible = cur.activeMarkSetId
    ? cur.marks.filter((m) => m.markSetId === cur.activeMarkSetId)
    : cur.marks;
  if (visible.length === 0) return null;
  const curIdx = visible.findIndex((m) => m.id === cur.focusedMarkId);
  const nextIdx = curIdx < 0 ? 0 : (curIdx + delta + visible.length) % visible.length;
  const nextMark = visible[nextIdx];
  emitMarks(norm, { ...cur, focusedMarkId: nextMark.id });
  return nextMark;
}

export function addUserResourceMark(
  targetPath: string,
  input: Omit<ResourceAnnotationMark, "id" | "targetPath" | "author" | "index" | "tone" | "createdAt"> & {
    readonly tone?: ResourceMarkTone;
  }
): ResourceAnnotationMark {
  const norm = normalizeVaultPath(targetPath);
  const cur = getResourceMarksSnapshot(norm);
  const now = Date.now();
  const raw: ResourceAnnotationMark = {
    ...input,
    id: `umk-${++markSeq}-${now.toString(36)}`,
    targetPath: norm,
    author: "user",
    tone: input.tone ?? "user",
    index: 0,
    createdAt: now,
  };
  const merged = reindexMarks([...cur.marks, raw]);
  const stored = merged.find((m) => m.id === raw.id) ?? raw;
  emitMarks(norm, { ...cur, marks: merged, focusedMarkId: stored.id });
  schedulePersistMarks(
    norm,
    "default",
    "기본 마크",
    merged.filter((m) => !m.markSetId),
    "replace_set"
  );
  return stored;
}

export function removeResourceMark(targetPath: string, markId: string): void {
  const norm = normalizeVaultPath(targetPath);
  const cur = getResourceMarksSnapshot(norm);
  const target = cur.marks.find((m) => m.id === markId);
  const filtered = reindexMarks(cur.marks.filter((m) => m.id !== markId));
  emitMarks(norm, {
    ...cur,
    marks: filtered,
    focusedMarkId: cur.focusedMarkId === markId ? null : cur.focusedMarkId,
  });
  if (target) {
    const sid = target.markSetId ?? "default";
    schedulePersistMarks(
      norm,
      sid,
      target.markSetTitle ?? sid,
      filtered.filter((m) => (m.markSetId ?? "default") === sid),
      "replace_set"
    );
  }
}

export function clearResourceMarks(targetPath: string, author?: ResourceMarkAuthor, markSetId?: string): void {
  const norm = normalizeVaultPath(targetPath);
  const cur = getResourceMarksSnapshot(norm);
  const remaining = markSetId
    ? reindexMarks(cur.marks.filter((m) => m.markSetId !== markSetId))
    : author
    ? reindexMarks(cur.marks.filter((m) => m.author !== author))
    : [];
  const stillHasFocus = remaining.some((m) => m.id === cur.focusedMarkId);
  const nextActiveSet =
    markSetId && cur.activeMarkSetId === markSetId
      ? null
      : remaining.length === 0
      ? null
      : cur.activeMarkSetId ?? null;
  emitMarks(norm, {
    marks: remaining,
    focusedMarkId: stillHasFocus ? cur.focusedMarkId : null,
    activeMarkSetId: nextActiveSet,
  });
  if (markSetId) {
    schedulePersistMarks(norm, markSetId, markSetId, [], "delete");
  } else if (!author) {
    schedulePersistMarks(norm, "default", "기본 마크", [], "replace");
  }
}

export function focusResourceMark(targetPath: string, markId: string | null): void {
  const norm = normalizeVaultPath(targetPath);
  const cur = getResourceMarksSnapshot(norm);
  emitMarks(norm, { ...cur, focusedMarkId: markId });
}

export function reportResourceViewerState(input: Omit<ResourceViewerSnapshot, "updatedAt">): void {
  const norm = normalizeVaultPath(input.path);
  viewerStates.set(norm, { ...input, path: norm, updatedAt: Date.now() });
  lastActiveViewerPath = norm;
}

export function clearResourceViewerState(path: string): void {
  const norm = normalizeVaultPath(path);
  viewerStates.delete(norm);
  if (lastActiveViewerPath === norm) {
    let latest: ResourceViewerSnapshot | null = null;
    for (const st of viewerStates.values()) {
      if (!latest || st.updatedAt > latest.updatedAt) latest = st;
    }
    lastActiveViewerPath = latest?.path ?? null;
  }
}

export function getActiveResourceViewerState(preferredPath?: string | null): ResourceViewerSnapshot | null {
  if (preferredPath) {
    const norm = normalizeVaultPath(preferredPath);
    const hit = viewerStates.get(norm);
    if (hit) return hit;
  }
  if (lastActiveViewerPath) {
    const hit = viewerStates.get(lastActiveViewerPath);
    if (hit) return hit;
  }
  let latest: ResourceViewerSnapshot | null = null;
  for (const st of viewerStates.values()) {
    if (!latest || st.updatedAt > latest.updatedAt) latest = st;
  }
  return latest;
}

export function requestAttachResourceMarkToAi(mark: ResourceAnnotationMark, prompt?: string): void {
  for (const fn of attachMarkListeners) fn(mark, prompt);
}

export function subscribeAttachResourceMarkToAi(listener: AttachMarkListener): () => void {
  attachMarkListeners.add(listener);
  return () => {
    attachMarkListeners.delete(listener);
  };
}
