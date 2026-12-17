export type V3EngineId = "google-adk" | "pydantic-ai";
export type V3PermissionMode = "auto-stage" | "ask" | "plan";
export type V3ForceRoute = "auto" | "resource" | "outline" | "resource_to_outline";

export const V3_ENGINE_ENDPOINTS: Record<V3EngineId, { readonly label: string; readonly baseUrl: string }> = {
  "google-adk": { label: "Google ADK (:8101 · ACP)", baseUrl: "http://127.0.0.1:8101" },
  "pydantic-ai": { label: "Pydantic AI (:8102 · ACP)", baseUrl: "http://127.0.0.1:8102" },
};

export const V3_MODEL_OPTIONS: readonly { readonly id: string; readonly label: string }[] = [
  { id: "gemini-3.8-flash-low", label: "Gemini 3.8 Flash (Low · 고속)" },
  { id: "gemini-3.8-flash-medium", label: "Gemini 3.8 Flash (Medium)" },
  { id: "gemini-4-hydrogen-medium", label: "Gemini 4 Hydrogen (Medium · 주력)" },
  { id: "claude-sonnet-5-5-medium", label: "Claude Sonnet 5.5 (Medium)" },
  { id: "gpt-oss-120b-medium", label: "GPT-OSS 120B (Medium)" },
];

export interface KernelEffect {
  readonly type:
    | "artifact.mutated"
    | "proposal.staged"
    | "entity.focus"
    | "validation.report"
    | "run.progress";
  readonly payload: Record<string, unknown>;
  readonly timestamp?: number;
}

export interface V3TraceEvent {
  readonly kind: string;
  readonly [key: string]: unknown;
}

export interface V3RunMetrics {
  readonly engine: string;
  readonly model: string;
  readonly routePattern: string;
  readonly durationMs: number;
  readonly toolCallCount: number;
  readonly handoffCount: number;
  readonly readPathCount: number;
  readonly effectCount: number;
  readonly lintBlocks: number;
  readonly coverageNudges: number;
}

export interface V3RunMessage {
  readonly runId: string;
  readonly sessionId: string;
  readonly text: string;
  readonly routePlan: Record<string, unknown>;
  readonly readPaths: string[];
  readonly metrics: V3RunMetrics;
}

export interface V3StagedProposal {
  readonly proposalId: string;
  readonly target: string;
  readonly summary: string;
  readonly opCount: number;
  readonly baseHash?: string;
  readonly ops?: Record<string, unknown>[];
  readonly status?: "proposed" | "applied" | "rejected" | "conflict";
  readonly batchId?: string;
}

export interface V3TestQuery {
  readonly id: string;
  readonly category: "resource" | "outline" | "outline+resource";
  readonly label: string;
  readonly prompt: string;
  readonly forceRoute: V3ForceRoute;
}

export interface V3VaultTreeEntry {
  readonly path: string;
  readonly ext: string;
  readonly size: number;
}

export interface V3VaultFilePayload {
  readonly path: string;
  readonly kind: "outline" | "pdf" | "text";
  readonly json?: Record<string, unknown>;
  readonly text?: string;
  readonly pageCount?: number;
  readonly pages?: { readonly page: number; readonly text: string }[];
  readonly marks?: {
    readonly userMarks?: Record<string, unknown>[];
    readonly aiMarkSets?: Record<
      string,
      {
        readonly markSetId: string;
        readonly title: string;
        readonly marks: {
          readonly page?: number;
          readonly bbox?: number[];
          readonly quote?: string;
          readonly label: string;
          readonly note?: string;
          readonly tone?: string;
        }[];
      }
    >;
  };
}

export interface V3HealthStatus {
  readonly ok: boolean;
  readonly engine?: string;
  readonly transport?: string;
  readonly agents?: string[];
  readonly error?: string;
}

export async function checkEngineHealth(engine: V3EngineId): Promise<V3HealthStatus> {
  const base = V3_ENGINE_ENDPOINTS[engine].baseUrl;
  try {
    const res = await fetch(`${base}/health`, { signal: AbortSignal.timeout(3000) });
    if (!res.ok) return { ok: false, error: `HTTP ${res.status}` };
    const data = (await res.json()) as { engine?: string; transport?: string; agents?: string[] };
    return { ok: true, engine: data.engine, transport: data.transport, agents: data.agents };
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : String(err) };
  }
}

export async function fetchTestQueries(engine: V3EngineId): Promise<V3TestQuery[]> {
  const base = V3_ENGINE_ENDPOINTS[engine].baseUrl;
  const res = await fetch(`${base}/v3/test-queries`);
  if (!res.ok) throw new Error(`test-queries failed: ${res.status}`);
  const data = (await res.json()) as { queries: V3TestQuery[] };
  return data.queries ?? [];
}

export function normalizeVaultRootInput(raw: string): string {
  return raw.trim().replace(/^["']+|["']+$/g, "").trim();
}

export async function ensureDemoVault(
  engine: V3EngineId,
  reset = false
): Promise<{
  readonly vaultRoot: string;
  readonly defaultOutline: string;
  readonly defaultPdf: string;
}> {
  const base = V3_ENGINE_ENDPOINTS[engine].baseUrl;
  const res = await fetch(`${base}/v3/vault/ensure-demo?reset=${reset ? "true" : "false"}`, { method: "POST" });
  if (!res.ok) throw new Error(`ensure-demo failed: ${res.status}`);
  return (await res.json()) as { vaultRoot: string; defaultOutline: string; defaultPdf: string };
}

export async function saveVaultFile(
  engine: V3EngineId,
  vaultRoot: string,
  path: string,
  content: string
): Promise<{ readonly ok: boolean; readonly path: string }> {
  const base = V3_ENGINE_ENDPOINTS[engine].baseUrl;
  const res = await fetch(`${base}/v3/vault/file`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ vaultRoot: normalizeVaultRootInput(vaultRoot), path, content }),
  });
  if (!res.ok) throw new Error(`save-file failed: HTTP ${res.status}`);
  return (await res.json()) as { ok: boolean; path: string };
}

export function buildVaultRawUrl(engine: V3EngineId, vaultRoot: string, path: string): string {
  const base = V3_ENGINE_ENDPOINTS[engine].baseUrl;
  return `${base}/v3/vault/raw?vaultRoot=${encodeURIComponent(normalizeVaultRootInput(vaultRoot))}&path=${encodeURIComponent(path)}`;
}

export interface V3VaultTreeResponse {
  readonly vaultRoot: string;
  readonly initialFile?: string | null;
  readonly files: V3VaultTreeEntry[];
}

export async function fetchVaultTreeWithMeta(engine: V3EngineId, vaultRoot: string): Promise<V3VaultTreeResponse> {
  const base = V3_ENGINE_ENDPOINTS[engine].baseUrl;
  const cleaned = normalizeVaultRootInput(vaultRoot);
  const res = await fetch(`${base}/v3/vault/tree?vaultRoot=${encodeURIComponent(cleaned)}`);
  if (!res.ok) {
    const detail = await res.text().catch(() => "");
    throw new Error(`볼트 열기 실패 (HTTP ${res.status}): ${detail || cleaned}`);
  }
  const data = (await res.json()) as V3VaultTreeResponse;
  return { vaultRoot: data.vaultRoot || cleaned, initialFile: data.initialFile ?? null, files: data.files ?? [] };
}

export async function fetchVaultTree(engine: V3EngineId, vaultRoot: string): Promise<V3VaultTreeEntry[]> {
  return (await fetchVaultTreeWithMeta(engine, vaultRoot)).files;
}

export async function fetchVaultFile(
  engine: V3EngineId,
  vaultRoot: string,
  path: string
): Promise<V3VaultFilePayload> {
  const base = V3_ENGINE_ENDPOINTS[engine].baseUrl;
  const cleaned = normalizeVaultRootInput(vaultRoot);
  const res = await fetch(
    `${base}/v3/vault/file?vaultRoot=${encodeURIComponent(cleaned)}&path=${encodeURIComponent(path)}`
  );
  if (!res.ok) {
    const detail = await res.text().catch(() => "");
    throw new Error(`파일 열기 실패 (HTTP ${res.status}): ${detail || path}`);
  }
  return (await res.json()) as V3VaultFilePayload;
}

export async function decideProposal(
  engine: V3EngineId,
  proposalId: string,
  sessionId: string,
  decision: "approved" | "rejected"
): Promise<{ readonly ok: boolean; readonly for_llm: string; readonly data?: Record<string, unknown> }> {
  const base = V3_ENGINE_ENDPOINTS[engine].baseUrl;
  const res = await fetch(`${base}/v3/proposals/${encodeURIComponent(proposalId)}/decide`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sessionId, decision }),
  });
  return (await res.json()) as { ok: boolean; for_llm: string; data?: Record<string, unknown> };
}

export async function undoBatch(
  engine: V3EngineId,
  batchId: string,
  sessionId: string
): Promise<{ readonly ok: boolean; readonly for_llm: string }> {
  const base = V3_ENGINE_ENDPOINTS[engine].baseUrl;
  const res = await fetch(
    `${base}/v3/undo/${encodeURIComponent(batchId)}?sessionId=${encodeURIComponent(sessionId)}`,
    { method: "POST" }
  );
  return (await res.json()) as { ok: boolean; for_llm: string };
}

export async function cancelV3Run(engine: V3EngineId, runId: string): Promise<void> {
  const base = V3_ENGINE_ENDPOINTS[engine].baseUrl;
  await fetch(`${base}/v3/runs/${encodeURIComponent(runId)}/cancel`, { method: "POST" }).catch(() => {});
}

export interface V3SpatialAnchor {
  readonly surface: "outline" | "markdown" | "pdf" | "image" | "base" | "explorer";
  readonly path: string;
  readonly itemIds?: string[];
  readonly page?: number;
  readonly bbox?: number[];
  readonly lines?: [number, number];
}

export interface V3ContextRef {
  readonly id: string;
  readonly kind: "file" | "bullet" | "region" | "deck" | "url";
  readonly handle: string;
  readonly label: string;
  readonly role: "target" | "reference";
  readonly access: "read" | "write";
  readonly anchor: V3SpatialAnchor;
  readonly preview?: string;
}

export interface StreamV3RunOptions {
  readonly engine: V3EngineId;
  readonly sessionId: string;
  readonly prompt: string;
  readonly vaultRoot: string;
  readonly activePath?: string | null;
  readonly model: string;
  readonly permissionMode: V3PermissionMode;
  readonly forceRoute: V3ForceRoute;
  readonly outlineScope?: { readonly path: string; readonly allowedNodeIds: string[]; readonly active: boolean } | null;
  readonly activeResourceViewer?: { readonly path: string; readonly activePage?: number } | null;
  readonly contextRefs?: readonly V3ContextRef[];
  readonly signal?: AbortSignal;
  readonly onStart?: (info: { readonly runId: string; readonly sessionId: string; readonly engine: string }) => void;
  readonly onTrace?: (trace: V3TraceEvent) => void;
  readonly onEffect?: (effect: KernelEffect) => void;
  readonly onMessage?: (msg: V3RunMessage) => void;
  readonly onError?: (err: string) => void;
  readonly onDone?: () => void;
}

export async function streamV3Run(opts: StreamV3RunOptions): Promise<void> {
  const base = V3_ENGINE_ENDPOINTS[opts.engine].baseUrl;
  const res = await fetch(`${base}/v3/runs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    signal: opts.signal,
    body: JSON.stringify({
      sessionId: opts.sessionId,
      prompt: opts.prompt,
      vaultRoot: opts.vaultRoot,
      activePath: opts.activePath || null,
      model: opts.model,
      permissionMode: opts.permissionMode,
      forceRoute: opts.forceRoute,
      outlineScope: opts.outlineScope || null,
      activeResourceViewer: opts.activeResourceViewer || null,
      contextRefs: (opts.contextRefs ?? []).map((c) => ({
        kind: c.kind,
        handle: c.handle,
        label: c.label,
        role: c.role,
        access: c.access,
        anchor: c.anchor,
      })),
    }),
  });
  if (!res.ok || !res.body) {
    opts.onError?.(`서버 연결 실패 (HTTP ${res.status})`);
    opts.onDone?.();
    return;
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  const dispatchFrame = (frame: string) => {
    let eventName = "message";
    const dataLines: string[] = [];
    for (const rawLine of frame.split(/\r?\n/)) {
      if (rawLine.startsWith("event:")) {
        eventName = rawLine.slice(6).trim();
      } else if (rawLine.startsWith("data:")) {
        dataLines.push(rawLine.slice(5).trim());
      }
    }
    if (dataLines.length === 0) return;
    let payload: unknown;
    try {
      payload = JSON.parse(dataLines.join("\n"));
    } catch {
      return;
    }
    if (eventName === "start") {
      opts.onStart?.(payload as { runId: string; sessionId: string; engine: string });
    } else if (eventName === "trace") {
      opts.onTrace?.(payload as V3TraceEvent);
    } else if (eventName === "effect") {
      opts.onEffect?.(payload as KernelEffect);
    } else if (eventName === "message") {
      opts.onMessage?.(payload as V3RunMessage);
    } else if (eventName === "error") {
      opts.onError?.(String((payload as { message?: string }).message ?? "알 수 없는 오류"));
    } else if (eventName === "done") {
      opts.onDone?.();
    }
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let sep = buffer.indexOf("\n\n");
    while (sep !== -1) {
      const frame = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      dispatchFrame(frame);
      sep = buffer.indexOf("\n\n");
    }
  }
  if (buffer.trim()) dispatchFrame(buffer);
}
