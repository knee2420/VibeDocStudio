import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  ChevronDown,
  ChevronRight,
  FileText,
  Folder,
  FolderOpen,
  GitCompare,
  ListTree,
  Lock,
  Paperclip,
  Play,
  Plus,
  RotateCcw,
  Search,
  Send,
  Sparkles,
  Square,
  Terminal,
  X,
} from "lucide-react";

import {
  V3_ENGINE_ENDPOINTS,
  V3_MODEL_OPTIONS,
  cancelV3Run,
  checkEngineHealth,
  decideProposal,
  ensureDemoVault,
  fetchTestQueries,
  fetchVaultFile,
  fetchVaultTreeWithMeta,
  normalizeVaultRootInput,
  streamV3Run,
  undoBatch,
  type KernelEffect,
  type V3ContextRef,
  type V3EngineId,
  type V3ForceRoute,
  type V3HealthStatus,
  type V3PermissionMode,
  type V3RunMetrics,
  type V3StagedProposal,
  type V3TestQuery,
  type V3TraceEvent,
  type V3VaultFilePayload,
  type V3VaultTreeEntry,
} from "../model/v3KernelClient";
import { V3OutlineEditor, type OutlineSelectionPayload } from "./V3OutlineEditor";
import { V3PairResourceEditor, type PairSelectionAttachPayload } from "./V3PairResourceEditor";

interface ChatEntry {
  readonly id: string;
  readonly role: "user" | "assistant" | "system";
  readonly engine?: V3EngineId;
  readonly text: string;
  readonly metrics?: V3RunMetrics;
}

interface AbRecord {
  readonly id: string;
  readonly prompt: string;
  readonly engine: V3EngineId;
  readonly metrics: V3RunMetrics;
}

interface FolderNode {
  readonly name: string;
  readonly fullPath: string;
  readonly folders: FolderNode[];
  readonly files: V3VaultTreeEntry[];
}

function buildFolderTree(entries: readonly V3VaultTreeEntry[]): FolderNode {
  function makeDir(name: string, fullPath: string) {
    return { name, fullPath, folders: new Map<string, any>(), files: [] as V3VaultTreeEntry[] };
  }
  const root = makeDir("", "");
  for (const e of entries) {
    const parts = e.path.split("/");
    let cur = root;
    for (let i = 0; i < parts.length - 1; i++) {
      const seg = parts[i];
      const fp = cur.fullPath ? `${cur.fullPath}/${seg}` : seg;
      let next = cur.folders.get(seg);
      if (!next) {
        next = makeDir(seg, fp);
        cur.folders.set(seg, next);
      }
      cur = next;
    }
    cur.files.push(e);
  }
  const toArray = (node: ReturnType<typeof makeDir>): FolderNode => ({
    name: node.name,
    fullPath: node.fullPath,
    folders: Array.from(node.folders.values())
      .sort((a, b) => a.name.localeCompare(b.name))
      .map(toArray),
    files: node.files.sort((a, b) => a.path.localeCompare(b.path)),
  });
  return toArray(root);
}

export const V3KernelLabPage: React.FC = () => {
  const [engine, setEngine] = useState<V3EngineId>("google-adk");
  const [model, setModel] = useState<string>(V3_MODEL_OPTIONS[0].id);
  const [permissionMode, setPermissionMode] = useState<V3PermissionMode>("auto-stage");
  const [forceRoute, setForceRoute] = useState<V3ForceRoute>("auto");
  const [health, setHealth] = useState<Record<V3EngineId, V3HealthStatus>>({
    "google-adk": { ok: false },
    "pydantic-ai": { ok: false },
  });

  const [sessionId, setSessionId] = useState<string>(() => `v3_${Math.random().toString(36).slice(2, 8)}`);
  const [vaultRoot, setVaultRoot] = useState<string>("");
  const [vaultError, setVaultError] = useState<string | null>(null);
  const [tree, setTree] = useState<V3VaultTreeEntry[]>([]);
  const [treeFilter, setTreeFilter] = useState<string>("");
  const [collapsedDirs, setCollapsedDirs] = useState<Record<string, boolean>>({});
  const [outlineFile, setOutlineFile] = useState<V3VaultFilePayload | null>(null);
  const [pairFile, setPairFile] = useState<V3VaultFilePayload | null>(null);
  const [lockedNodeIds, setLockedNodeIds] = useState<string[]>([]);
  const [activeOutlineSel, setActiveOutlineSel] = useState<OutlineSelectionPayload | null>(null);
  const [contextRefs, setContextRefs] = useState<V3ContextRef[]>([]);
  const [focusedPage, setFocusedPage] = useState<number | null>(null);

  const [queries, setQueries] = useState<V3TestQuery[]>([]);
  const [prompt, setPrompt] = useState<string>("");
  const [lastPrompt, setLastPrompt] = useState<{ prompt: string; forceRoute: V3ForceRoute } | null>(null);
  const [running, setRunning] = useState<boolean>(false);
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const ctxCounterRef = useRef<number>(1);

  const [rightTab, setRightTab] = useState<"chat" | "trace">("chat");
  const [chat, setChat] = useState<ChatEntry[]>([]);
  const [traces, setTraces] = useState<V3TraceEvent[]>([]);
  const [effects, setEffects] = useState<KernelEffect[]>([]);
  const [readPaths, setReadPaths] = useState<string[]>([]);
  const [proposals, setProposals] = useState<V3StagedProposal[]>([]);
  const [abRecords, setAbRecords] = useState<AbRecord[]>([]);

  const refreshHealth = useCallback(async () => {
    const [adk, pyd] = await Promise.all([checkEngineHealth("google-adk"), checkEngineHealth("pydantic-ai")]);
    setHealth({ "google-adk": adk, "pydantic-ai": pyd });
  }, []);

  useEffect(() => {
    void refreshHealth();
    const timer = window.setInterval(() => void refreshHealth(), 10000);
    return () => window.clearInterval(timer);
  }, [refreshHealth]);

  useEffect(() => {
    fetchTestQueries(engine)
      .then(setQueries)
      .catch(() => {});
  }, [engine, health]);

  const attachOutlineSelection = useCallback((payload: OutlineSelectionPayload, alsoLockScope: boolean) => {
    const idx = ctxCounterRef.current++;
    const ref: V3ContextRef = {
      id: `ctx_${Date.now()}_${idx}`,
      kind: "bullet",
      handle: `@불릿${idx}`,
      label: payload.label,
      role: "target",
      access: "write",
      anchor: { surface: "outline", path: payload.path, itemIds: payload.nodeIds },
      preview: payload.preview,
    };
    setContextRefs((prev) => [...prev, ref]);
    if (alsoLockScope) {
      setLockedNodeIds(payload.nodeIds);
    }
    setRightTab("chat");
  }, []);

  const attachPairSelection = useCallback((payload: PairSelectionAttachPayload) => {
    const idx = ctxCounterRef.current++;
    const ref: V3ContextRef = {
      id: `ctx_${Date.now()}_${idx}`,
      kind: payload.kind,
      handle: payload.surface === "pdf" ? `@영역${idx}` : `@선택${idx}`,
      label: payload.label,
      role: "reference",
      access: "read",
      anchor: {
        surface: payload.surface,
        path: payload.path,
        lines: payload.lines,
        page: payload.page,
        bbox: payload.bbox,
      },
      preview: payload.preview,
    };
    setContextRefs((prev) => [...prev, ref]);
    setRightTab("chat");
  }, []);

  const attachVaultFileToAi = useCallback((filePath: string) => {
    const idx = ctxCounterRef.current++;
    const isOutline = filePath.endsWith(".outline");
    const ref: V3ContextRef = {
      id: `ctx_${Date.now()}_${idx}`,
      kind: "file",
      handle: `@파일${idx}`,
      label: filePath.split("/").pop() ?? filePath,
      role: isOutline ? "target" : "reference",
      access: isOutline ? "write" : "read",
      anchor: {
        surface: isOutline ? "outline" : filePath.endsWith(".pdf") ? "pdf" : "markdown",
        path: filePath,
      },
      preview: filePath,
    };
    setContextRefs((prev) => [...prev, ref]);
    setRightTab("chat");
  }, []);

  const loadVaultTreeAndDefault = useCallback(
    async (eng: V3EngineId, rawRoot: string, preferredOutline?: string, preferredPair?: string) => {
      const cleaned = normalizeVaultRootInput(rawRoot);
      if (!cleaned) {
        setVaultError("볼트 루트 경로를 입력하세요.");
        return;
      }
      setVaultError(null);
      try {
        const res = await fetchVaultTreeWithMeta(eng, cleaned);
        const resolvedRoot = res.vaultRoot;
        const files = res.files;
        setVaultRoot(resolvedRoot);
        setTree(files);
        setLockedNodeIds([]);
        const initFile = res.initialFile || undefined;
        const olPath =
          preferredOutline ||
          (initFile && initFile.endsWith(".outline") ? initFile : undefined) ||
          files.find((f) => f.ext === ".outline")?.path;
        const pairPath =
          preferredPair ||
          (initFile && !initFile.endsWith(".outline") ? initFile : undefined) ||
          files.find((f) => f.ext === ".pdf" || f.ext === ".md")?.path;
        setOutlineFile(olPath ? await fetchVaultFile(eng, resolvedRoot, olPath) : null);
        setPairFile(pairPath ? await fetchVaultFile(eng, resolvedRoot, pairPath) : null);
        setChat((prev) => [
          ...prev,
          { id: `sys_${Date.now()}`, role: "system", text: `볼트 로드 완료 (${files.length}개 파일): ${resolvedRoot}` },
        ]);
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        setVaultError(msg);
        setChat((prev) => [...prev, { id: `err_${Date.now()}`, role: "system", text: msg }]);
      }
    },
    []
  );

  const handleInitDemoVault = useCallback(
    async (reset = false) => {
      setVaultError(null);
      try {
        const demo = await ensureDemoVault(engine, reset);
        setVaultRoot(demo.vaultRoot);
        setLockedNodeIds([]);
        setContextRefs([]);
        setProposals([]);
        setReadPaths([]);
        if (reset) {
          setSessionId(`v3_${Math.random().toString(36).slice(2, 8)}`);
        }
        await loadVaultTreeAndDefault(engine, demo.vaultRoot, demo.defaultOutline, demo.defaultPdf);
      } catch (err) {
        const msg = `데모 볼트 연결 실패 (${V3_ENGINE_ENDPOINTS[engine].baseUrl}): ${err instanceof Error ? err.message : String(err)}`;
        setVaultError(msg);
        setChat((prev) => [...prev, { id: `err_${Date.now()}`, role: "system", text: msg }]);
      }
    },
    [engine, loadVaultTreeAndDefault]
  );

  const openFileFromTree = useCallback(
    async (rawPath: string) => {
      if (!vaultRoot) return;
      const target = rawPath.trim();
      const matched =
        tree.find((f) => f.path === target) ??
        tree.find((f) => f.path.toLowerCase().endsWith("/" + target.toLowerCase())) ??
        tree.find((f) => f.path.toLowerCase().includes(target.toLowerCase()));
      const finalPath = matched?.path ?? target;
      try {
        const loaded = await fetchVaultFile(engine, vaultRoot, finalPath);
        if (loaded.kind === "outline") {
          setOutlineFile(loaded);
          setLockedNodeIds([]);
        } else {
          setPairFile(loaded);
          setFocusedPage(null);
        }
      } catch (err) {
        setChat((prev) => [
          ...prev,
          { id: `err_${Date.now()}`, role: "system", text: `파일 열기 실패(${finalPath}): ${err instanceof Error ? err.message : String(err)}` },
        ]);
      }
    },
    [engine, tree, vaultRoot]
  );

  const runPrompt = useCallback(
    async (override?: { readonly engine?: V3EngineId; readonly prompt?: string; readonly forceRoute?: V3ForceRoute }) => {
      const targetEngine = override?.engine ?? engine;
      const text = (override?.prompt ?? prompt).trim();
      const route = override?.forceRoute ?? forceRoute;
      if (!text || running) return;
      if (!vaultRoot.trim()) {
        setVaultError("먼저 상단에 볼트 경로를 입력 후 Enter를 누르거나 [데모]를 클릭하세요.");
        return;
      }

      setRunning(true);
      setLastPrompt({ prompt: text, forceRoute: route });
      const ctxLabel = contextRefs.length > 0 ? `[첨부: ${contextRefs.map((c) => `${c.handle}(${c.label})`).join(", ")}]\n` : "";
      setChat((prev) => [...prev, { id: `u_${Date.now()}`, role: "user", engine: targetEngine, text: `${ctxLabel}${text}` }]);
      const ac = new AbortController();
      abortRef.current = ac;

      try {
        await streamV3Run({
          engine: targetEngine,
          sessionId,
          prompt: text,
          vaultRoot,
          activePath: outlineFile?.path ?? pairFile?.path ?? null,
          model,
          permissionMode,
          forceRoute: route,
          outlineScope:
            lockedNodeIds.length > 0 && outlineFile
              ? { path: outlineFile.path, allowedNodeIds: lockedNodeIds, active: true }
              : null,
          activeResourceViewer:
            pairFile && pairFile.kind === "pdf" ? { path: pairFile.path, activePage: focusedPage ?? 1 } : null,
          contextRefs,
          signal: ac.signal,
          onStart: (info) => setActiveRunId(info.runId),
          onTrace: (tr) => setTraces((prev) => [...prev.slice(-120), tr]),
          onEffect: (eff) => {
            setEffects((prev) => [...prev.slice(-120), eff]);
            if (eff.type === "proposal.staged") {
              const p = eff.payload;
              setProposals((prev) => [
                {
                  proposalId: String(p.proposalId ?? ""),
                  target: String(p.target ?? ""),
                  summary: String(p.summary ?? ""),
                  opCount: Number(p.opCount ?? 0),
                  baseHash: p.baseHash ? String(p.baseHash) : undefined,
                  ops: Array.isArray(p.ops) ? (p.ops as Record<string, unknown>[]) : [],
                  status: "proposed",
                },
                ...prev,
              ]);
            } else if (eff.type === "artifact.mutated") {
              const mutatedTarget = String(eff.payload.target ?? eff.payload.path ?? "");
              if (mutatedTarget && vaultRoot) {
                void fetchVaultFile(targetEngine, vaultRoot, mutatedTarget)
                  .then((loaded) => {
                    if (loaded.kind === "outline") setOutlineFile(loaded);
                    else setPairFile(loaded);
                  })
                  .catch(() => {});
              }
            } else if (eff.type === "entity.focus") {
              const target = String(eff.payload.target ?? "");
              const anchor = (eff.payload.anchor ?? {}) as { page?: number };
              if (target && vaultRoot) {
                void fetchVaultFile(targetEngine, vaultRoot, target)
                  .then((loaded) => {
                    if (loaded.kind !== "outline") {
                      setPairFile(loaded);
                      if (anchor.page) setFocusedPage(anchor.page);
                    }
                  })
                  .catch(() => {});
              }
            }
          },
          onMessage: (msg) => {
            setReadPaths(msg.readPaths ?? []);
            setChat((prev) => [
              ...prev,
              {
                id: `a_${Date.now()}`,
                role: "assistant",
                engine: targetEngine,
                text: msg.text,
                metrics: msg.metrics,
              },
            ]);
            setAbRecords((prev) => [
              { id: msg.runId, prompt: text.slice(0, 48), engine: targetEngine, metrics: msg.metrics },
              ...prev.slice(0, 19),
            ]);
          },
          onError: (errMsg) => {
            setChat((prev) => [...prev, { id: `e_${Date.now()}`, role: "system", text: `오류: ${errMsg}` }]);
          },
          onDone: () => {
            setRunning(false);
            setActiveRunId(null);
          },
        });
      } catch (err) {
        if ((err as Error).name !== "AbortError") {
          setChat((prev) => [
            ...prev,
            { id: `e_${Date.now()}`, role: "system", text: `실행 중단: ${err instanceof Error ? err.message : String(err)}` },
          ]);
        }
        setRunning(false);
        setActiveRunId(null);
      }
    },
    [contextRefs, engine, focusedPage, forceRoute, lockedNodeIds, model, outlineFile, pairFile, permissionMode, prompt, running, sessionId, vaultRoot]
  );

  const handleCancel = useCallback(async () => {
    if (activeRunId) await cancelV3Run(engine, activeRunId);
    abortRef.current?.abort();
    setRunning(false);
  }, [activeRunId, engine]);

  const handleApproveProposal = useCallback(
    async (proposalId: string) => {
      const res = await decideProposal(engine, proposalId, sessionId, "approved");
      setProposals((prev) =>
        prev.map((p) =>
          p.proposalId === proposalId
            ? { ...p, status: res.ok ? "applied" : "conflict", batchId: String(res.data?.batchId ?? "") }
            : p
        )
      );
      setChat((prev) => [...prev, { id: `prop_${Date.now()}`, role: "system", text: res.for_llm }]);
      if (res.ok && outlineFile && vaultRoot) {
        setOutlineFile(await fetchVaultFile(engine, vaultRoot, outlineFile.path));
      }
    },
    [engine, outlineFile, sessionId, vaultRoot]
  );

  const handleRejectProposal = useCallback(
    async (proposalId: string) => {
      const res = await decideProposal(engine, proposalId, sessionId, "rejected");
      setProposals((prev) => prev.map((p) => (p.proposalId === proposalId ? { ...p, status: "rejected" } : p)));
      setChat((prev) => [...prev, { id: `prop_${Date.now()}`, role: "system", text: res.for_llm }]);
    },
    [engine, sessionId]
  );

  const handleUndoBatch = useCallback(
    async (batchId: string) => {
      const res = await undoBatch(engine, batchId, sessionId);
      setChat((prev) => [...prev, { id: `undo_${Date.now()}`, role: "system", text: res.for_llm }]);
      if (res.ok && outlineFile && vaultRoot) {
        setOutlineFile(await fetchVaultFile(engine, vaultRoot, outlineFile.path));
      }
    },
    [engine, outlineFile, sessionId, vaultRoot]
  );

  const handleReplayOtherEngine = useCallback(() => {
    if (!lastPrompt || running) return;
    const other: V3EngineId = engine === "google-adk" ? "pydantic-ai" : "google-adk";
    setEngine(other);
    void runPrompt({ engine: other, prompt: lastPrompt.prompt, forceRoute: lastPrompt.forceRoute });
  }, [engine, lastPrompt, runPrompt, running]);

  const filteredTree = useMemo(() => {
    const q = treeFilter.trim().toLowerCase();
    const list = q ? tree.filter((f) => f.path.toLowerCase().includes(q)) : tree;
    return buildFolderTree(list);
  }, [tree, treeFilter]);

  const renderFolder = (node: FolderNode, depth = 0): React.ReactNode => {
    const isCollapsed = node.fullPath ? Boolean(collapsedDirs[node.fullPath]) : false;
    return (
      <div key={node.fullPath || "__root__"} className={depth > 0 ? "pl-2.5 border-l border-slate-800/80 ml-1.5" : ""}>
        {node.fullPath ? (
          <button
            type="button"
            onClick={() => setCollapsedDirs((prev) => ({ ...prev, [node.fullPath]: !prev[node.fullPath] }))}
            className="w-full flex items-center gap-1 rounded px-1.5 py-0.5 text-left text-[11px] text-slate-400 hover:bg-slate-800/60 hover:text-slate-200"
          >
            {isCollapsed ? <ChevronRight className="h-3 w-3 shrink-0" /> : <ChevronDown className="h-3 w-3 shrink-0" />}
            <Folder className="h-3 w-3 shrink-0 text-amber-400/80" />
            <span className="truncate font-medium">{node.name}</span>
          </button>
        ) : null}
        {!isCollapsed ? (
          <div className="space-y-0.5">
            {node.folders.map((sub) => renderFolder(sub, depth + 1))}
            {node.files.map((f) => {
              const name = f.path.split("/").pop() ?? f.path;
              const isOutline = f.ext === ".outline";
              const isSelected = outlineFile?.path === f.path || pairFile?.path === f.path;
              return (
                <div
                  key={f.path}
                  className={`group flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] ${
                    isSelected ? "bg-indigo-600/25 text-indigo-200" : "text-slate-300 hover:bg-slate-800/70"
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => void openFileFromTree(f.path)}
                    className="flex flex-1 min-w-0 items-center gap-1.5 text-left"
                    title={f.path}
                  >
                    {isOutline ? (
                      <ListTree className="h-3.5 w-3.5 shrink-0 text-indigo-400" />
                    ) : (
                      <FileText className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                    )}
                    <span className="truncate">{name}</span>
                  </button>
                  <button
                    type="button"
                    data-outline-tree=""
                    onMouseDown={(e) => {
                      e.preventDefault();
                      e.stopPropagation();
                    }}
                    onClick={(e) => {
                      e.stopPropagation();
                      attachVaultFileToAi(f.path);
                    }}
                    className="opacity-0 group-hover:opacity-100 rounded p-0.5 text-slate-400 hover:bg-indigo-600/40 hover:text-white shrink-0 cursor-pointer"
                    title="이 파일을 AI 컨텍스트로 첨부"
                  >
                    <Plus className="h-3 w-3" />
                  </button>
                </div>
              );
            })}
          </div>
        ) : null}
      </div>
    );
  };

  return (
    <div className="obs-theme-dark flex h-full w-full flex-col bg-(--obs-bg-primary) text-(--obs-text-normal) overflow-hidden">
      {/* 상단 실험 콕핏 툴바 */}
      <header className="flex flex-wrap items-center gap-2 border-b border-slate-800 bg-slate-900/95 px-3 py-2 text-xs select-none">
        <div className="flex items-center gap-1.5 font-semibold text-indigo-300">
          <Sparkles className="h-4 w-4" />
          <span>v3-kernel-lab</span>
        </div>

        <div className="flex items-center rounded-md border border-slate-700 bg-slate-950 p-0.5">
          {(["google-adk", "pydantic-ai"] as const).map((eid) => {
            const active = engine === eid;
            const up = health[eid]?.ok;
            return (
              <button
                key={eid}
                type="button"
                onClick={() => setEngine(eid)}
                className={`flex items-center gap-1.5 rounded px-2.5 py-1 text-[11px] font-medium transition ${
                  active ? "bg-indigo-600 text-white" : "text-slate-400 hover:text-slate-200"
                }`}
              >
                <span className={`h-2 w-2 rounded-full ${up ? "bg-emerald-400" : "bg-rose-500"}`} />
                {V3_ENGINE_ENDPOINTS[eid].label}
              </button>
            );
          })}
        </div>

        <select
          value={model}
          onChange={(e) => setModel(e.target.value)}
          className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-200"
        >
          {V3_MODEL_OPTIONS.map((m) => (
            <option key={m.id} value={m.id}>
              {m.label}
            </option>
          ))}
        </select>

        <select
          value={permissionMode}
          onChange={(e) => setPermissionMode(e.target.value as V3PermissionMode)}
          className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-200"
        >
          <option value="auto-stage">권한: auto-stage</option>
          <option value="ask">권한: ask</option>
          <option value="plan">권한: plan (읽기 전용)</option>
        </select>

        <div className="flex flex-1 items-center gap-1.5 min-w-[260px]">
          <input
            value={vaultRoot}
            onChange={(e) => {
              setVaultRoot(e.target.value);
              if (vaultError) setVaultError(null);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                void loadVaultTreeAndDefault(engine, vaultRoot);
              }
            }}
            placeholder="로컬 폴더 또는 .outline 파일 경로 붙여넣기 후 Enter"
            className="flex-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] font-mono text-slate-200 focus:border-indigo-500 focus:outline-none"
          />
          <button
            type="button"
            onClick={() => void loadVaultTreeAndDefault(engine, vaultRoot)}
            className="inline-flex items-center gap-1 rounded bg-indigo-600/80 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-indigo-500"
          >
            열기
          </button>
          <button
            type="button"
            onClick={() => void handleInitDemoVault(false)}
            className="inline-flex items-center gap-1 rounded bg-emerald-700 px-2 py-1 text-[11px] font-medium text-white hover:bg-emerald-600"
          >
            <FolderOpen className="h-3.5 w-3.5" /> 데모
          </button>
          <button
            type="button"
            onClick={() => void handleInitDemoVault(true)}
            className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-1 text-[11px] text-emerald-200 hover:bg-emerald-500/20"
            title="데모 볼트를 초기 상태로 리셋"
          >
            <RotateCcw className="h-3 w-3" /> 초기화
          </button>
        </div>

        <button
          type="button"
          disabled={!lastPrompt || running}
          onClick={handleReplayOtherEngine}
          className="inline-flex items-center gap-1 rounded border border-amber-500/40 bg-amber-500/15 px-2.5 py-1 text-[11px] font-medium text-amber-200 hover:bg-amber-500/25 disabled:opacity-40"
        >
          <GitCompare className="h-3.5 w-3.5" /> 반대 엔진 A/B
        </button>

        <button
          type="button"
          onClick={() => {
            setSessionId(`v3_${Math.random().toString(36).slice(2, 8)}`);
            setReadPaths([]);
            setProposals([]);
            setTraces([]);
            setEffects([]);
            setContextRefs([]);
          }}
          className="rounded border border-slate-700 px-2 py-1 text-[11px] text-slate-400 hover:text-slate-200"
        >
          새 세션 ({sessionId})
        </button>
      </header>

      {vaultError ? (
        <div className="border-b border-rose-500/40 bg-rose-500/15 px-3 py-1.5 text-xs text-rose-200">
          {vaultError}
        </div>
      ) : null}

      {/* 본문 3단 레이아웃 */}
      <div className="flex flex-1 min-h-0">
        {/* 좌측: 접이식 폴더 탐색기 */}
        <aside className="w-60 shrink-0 border-r border-slate-800 bg-slate-900/50 flex flex-col select-none">
          <div className="border-b border-slate-800 p-2 space-y-1.5">
            <div className="text-[11px] font-semibold text-slate-300 flex items-center justify-between">
              <span>볼트 탐색기 ({tree.length})</span>
              <span className="text-[10px] text-slate-500">호버 + 첨부</span>
            </div>
            <div className="relative">
              <Search className="h-3 w-3 text-slate-500 absolute left-2 top-1.5" />
              <input
                value={treeFilter}
                onChange={(e) => setTreeFilter(e.target.value)}
                placeholder="파일 필터..."
                className="w-full rounded border border-slate-800 bg-slate-950 pl-6 pr-2 py-1 text-[11px] text-slate-200 focus:border-indigo-500 focus:outline-none"
              />
            </div>
          </div>
          <div className="flex-1 overflow-auto p-1.5">
            {tree.length > 0 ? (
              renderFolder(filteredTree)
            ) : (
              <div className="p-2 text-[11px] text-slate-500 leading-relaxed">
                상단에 로컬 폴더나 `.outline` 경로를 붙여넣고 <b>Enter</b>(또는 <b>[열기]</b>)를 누르세요.
              </div>
            )}
          </div>
        </aside>

        {/* 중앙: 정품 @vibe/outliner/editor + 정품 MD/PDF 페어 뷰 */}
        <main className="flex-1 min-w-0 grid grid-cols-2 divide-x divide-slate-800">
          <section className="min-h-0 overflow-hidden">
            {outlineFile ? (
              <V3OutlineEditor
                engine={engine}
                vaultRoot={vaultRoot}
                path={outlineFile.path}
                rawJson={outlineFile.json}
                lockedNodeIds={lockedNodeIds}
                onSetLockedNodeIds={setLockedNodeIds}
                onAttachSelectionToAi={attachOutlineSelection}
                onSelectionChange={setActiveOutlineSel}
                onOpenLinkTarget={(t) => void openFileFromTree(t)}
                proposals={proposals}
                onApproveProposal={(pid) => void handleApproveProposal(pid)}
                onRejectProposal={(pid) => void handleRejectProposal(pid)}
                onUndoBatch={(bid) => void handleUndoBatch(bid)}
              />
            ) : (
              <div className="flex h-full items-center justify-center text-xs text-slate-500">
                좌측에서 `.outline` 파일을 선택하면 정품 Outliner 편집기로 열립니다.
              </div>
            )}
          </section>

          <section className="min-h-0 overflow-hidden">
            <V3PairResourceEditor
              engine={engine}
              vaultRoot={vaultRoot}
              file={pairFile}
              focusedPage={focusedPage}
              onActivePageChange={(p) => setFocusedPage(p)}
              onOpenLinkTarget={(t) => void openFileFromTree(t)}
              onAttachSelectionToAi={attachPairSelection}
            />
          </section>
        </main>

        {/* 우측: Composer + Kernel Trace / A·B 비교 */}
        <aside className="w-[410px] shrink-0 border-l border-slate-800 bg-slate-900/70 flex flex-col">
          <div className="flex border-b border-slate-800 text-xs select-none">
            <button
              type="button"
              onClick={() => setRightTab("chat")}
              className={`flex-1 flex items-center justify-center gap-1.5 py-2 font-medium ${
                rightTab === "chat" ? "border-b-2 border-indigo-500 text-indigo-200" : "text-slate-400"
              }`}
            >
              <Send className="h-3.5 w-3.5" /> Chat & 테스트 쿼리
            </button>
            <button
              type="button"
              onClick={() => setRightTab("trace")}
              className={`flex-1 flex items-center justify-center gap-1.5 py-2 font-medium ${
                rightTab === "trace" ? "border-b-2 border-indigo-500 text-indigo-200" : "text-slate-400"
              }`}
            >
              <Activity className="h-3.5 w-3.5" /> Trace & A/B ({traces.length})
            </button>
          </div>

          {rightTab === "chat" ? (
            <div className="flex flex-1 flex-col min-h-0">
              <div className="border-b border-slate-800 p-2 space-y-1.5 bg-slate-950/60 max-h-36 overflow-auto select-none">
                <div className="text-[10px] font-semibold text-slate-400 uppercase tracking-wide">
                  검증 쿼리 프리셋 (Resource · Outline · 연동)
                </div>
                <div className="flex flex-wrap gap-1">
                  {queries.map((q) => {
                    const badge =
                      q.category === "outline+resource"
                        ? "border-amber-500/40 bg-amber-500/10 text-amber-200 hover:bg-amber-500/20"
                        : q.category === "outline"
                          ? "border-indigo-500/40 bg-indigo-500/10 text-indigo-200 hover:bg-indigo-500/20"
                          : "border-emerald-500/40 bg-emerald-500/10 text-emerald-200 hover:bg-emerald-500/20";
                    return (
                      <button
                        key={q.id}
                        type="button"
                        disabled={running}
                        onClick={() => {
                          setPrompt(q.prompt);
                          setForceRoute(q.forceRoute);
                          void runPrompt({ prompt: q.prompt, forceRoute: q.forceRoute });
                        }}
                        className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] ${badge} disabled:opacity-40`}
                        title={q.prompt}
                      >
                        <Play className="h-2.5 w-2.5" />
                        <span className="font-mono font-semibold">{q.id}</span>
                        <span>{q.label}</span>
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="flex-1 overflow-auto p-3 space-y-2.5 select-text">
                {chat.map((c) => (
                  <div
                    key={c.id}
                    className={`rounded-lg p-2.5 text-xs leading-relaxed ${
                      c.role === "user"
                        ? "bg-indigo-600/25 border border-indigo-500/35 text-indigo-100 ml-6"
                        : c.role === "system"
                          ? "bg-slate-800/80 border border-slate-700 text-slate-300 text-[11px]"
                          : "bg-slate-950 border border-slate-800 text-slate-200 mr-2"
                    }`}
                  >
                    {c.engine ? (
                      <div className="mb-1 flex items-center justify-between text-[10px] text-slate-400">
                        <span className="font-mono font-semibold text-indigo-300">{c.engine}</span>
                        {c.metrics ? (
                          <span>
                            {c.metrics.routePattern} · {(c.metrics.durationMs / 1000).toFixed(1)}s · 도구 {c.metrics.toolCallCount}회 ·
                            read {c.metrics.readPathCount}
                          </span>
                        ) : null}
                      </div>
                    ) : null}
                    <pre className="whitespace-pre-wrap font-sans break-words">{c.text}</pre>
                  </div>
                ))}
              </div>

              {/* 입력창 + 컨텍스트 첨부 칩 영역 */}
              <div className="border-t border-slate-800 p-2.5 space-y-2 bg-slate-950">
                <div className="flex items-center justify-between text-[11px]">
                  <span className="text-slate-400">라우팅 모드:</span>
                  <select
                    value={forceRoute}
                    onChange={(e) => setForceRoute(e.target.value as V3ForceRoute)}
                    className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px]"
                  >
                    <option value="auto">Auto (Lead 자동 분류)</option>
                    <option value="resource">Force: resource-agent</option>
                    <option value="outline">Force: outline-agent</option>
                    <option value="resource_to_outline">Force: resource → outline 연동</option>
                  </select>
                </div>

                {/* v2 ai-composer 스타일 통합 입력 박스 (상단 첨부 칩 + 하단 textarea) */}
                <div className="rounded-md border border-slate-700 bg-slate-900 focus-within:border-indigo-500 overflow-hidden">
                  {/* 첨부된 컨텍스트 칩 & 현재 선택 빠른 첨부 */}
                  <div
                    data-outline-tree=""
                    className="flex flex-wrap items-center gap-1 border-b border-slate-800/90 bg-slate-900/90 px-2 py-1.5 select-none min-h-[30px]"
                  >
                    {contextRefs.map((ref) => (
                      <span
                        key={ref.id}
                        className={`inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-[10px] ${
                          ref.role === "target"
                            ? "border-indigo-400/60 bg-indigo-500/25 text-indigo-100"
                            : "border-emerald-400/50 bg-emerald-500/20 text-emerald-100"
                        }`}
                        title={ref.preview || ref.label}
                      >
                        <button
                          type="button"
                          onClick={() => setPrompt((cur) => `${cur ? cur + " " : ""}${ref.handle} `)}
                          className="font-mono font-semibold hover:underline cursor-pointer"
                          title="클릭하여 입력창에 핸들 삽입"
                        >
                          {ref.handle}
                        </button>
                        <span className="truncate max-w-[115px] opacity-90">{ref.label}</span>
                        <button
                          type="button"
                          onClick={() =>
                            setContextRefs((prev) =>
                              prev.map((c) =>
                                c.id === ref.id
                                  ? { ...c, role: c.role === "target" ? "reference" : "target", access: c.role === "target" ? "read" : "write" }
                                  : c
                              )
                            )
                          }
                          className="rounded bg-black/30 px-1 text-[9px] hover:bg-black/50 cursor-pointer"
                          title="역할 전환 (수정 대상 target ↔ 읽기 참조 reference)"
                        >
                          {ref.role === "target" ? "대상" : "참조"}
                        </button>
                        <button
                          type="button"
                          onClick={() => setContextRefs((prev) => prev.filter((c) => c.id !== ref.id))}
                          className="hover:text-rose-300 cursor-pointer"
                        >
                          <X className="h-2.5 w-2.5" />
                        </button>
                      </span>
                    ))}

                    {activeOutlineSel ? (
                      <button
                        type="button"
                        data-outline-tree=""
                        onMouseDown={(e) => {
                          e.preventDefault();
                          e.stopPropagation();
                        }}
                        onClick={(e) => {
                          e.stopPropagation();
                          attachOutlineSelection(activeOutlineSel, false);
                        }}
                        className="inline-flex items-center gap-1 rounded-md border border-dashed border-indigo-400/50 bg-indigo-500/10 px-1.5 py-0.5 text-[10px] text-indigo-300 hover:bg-indigo-500/20 cursor-pointer"
                        title={`현재 선택 불릿 첨부: ${activeOutlineSel.preview}`}
                      >
                        <Paperclip className="h-2.5 w-2.5" />+ 현재 불릿({activeOutlineSel.nodeIds.length}) 첨부
                      </button>
                    ) : contextRefs.length === 0 ? (
                      <span className="text-[10px] text-slate-500">
                        불릿·줄·PDF 영역 선택 또는 좌측 파일 `+`로 컨텍스트 첨부
                      </span>
                    ) : null}

                    {lockedNodeIds.length > 0 ? (
                      <span className="inline-flex items-center gap-1 rounded-md border border-amber-400/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-200">
                        <Lock className="h-2.5 w-2.5" />
                        scope: {lockedNodeIds.length}개
                      </span>
                    ) : null}
                  </div>

                  <textarea
                    rows={3}
                    value={prompt}
                    onChange={(e) => setPrompt(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                        e.preventDefault();
                        void runPrompt();
                      }
                    }}
                    placeholder="지시를 입력하세요 (첨부 칩 클릭 시 @불릿1 삽입 · Ctrl+Enter 실행)..."
                    className="w-full resize-none bg-transparent p-2 text-xs text-slate-100 focus:outline-none"
                  />
                </div>
                <div className="flex justify-end gap-2">
                  {running ? (
                    <button
                      type="button"
                      onClick={() => void handleCancel()}
                      className="inline-flex items-center gap-1 rounded bg-rose-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-rose-500"
                    >
                      <Square className="h-3.5 w-3.5" /> 중지 (Cancel)
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={() => void runPrompt()}
                      className="inline-flex items-center gap-1 rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
                    >
                      <Send className="h-3.5 w-3.5" /> 실행 ({engine})
                    </button>
                  )}
                </div>
              </div>
            </div>
          ) : (
            <div className="flex-1 overflow-auto p-3 space-y-3 text-xs select-text">
              <div className="rounded border border-slate-800 bg-slate-950 p-2">
                <div className="text-[11px] font-semibold text-emerald-300 mb-1">
                  세션 readPaths (H15 교차 검증 공유 상태 · {readPaths.length}건)
                </div>
                <div className="flex flex-wrap gap-1">
                  {readPaths.length > 0 ? (
                    readPaths.map((rp) => (
                      <span key={rp} className="rounded bg-emerald-500/15 border border-emerald-500/30 px-1.5 py-0.5 font-mono text-[10px] text-emerald-200">
                        {rp}
                      </span>
                    ))
                  ) : (
                    <span className="text-[11px] text-slate-500">아직 열람된 파일 없음</span>
                  )}
                </div>
              </div>

              <div className="rounded border border-slate-800 bg-slate-950 p-2">
                <div className="text-[11px] font-semibold text-amber-300 mb-1.5">Google ADK vs Pydantic AI 실행 비교표</div>
                {abRecords.length > 0 ? (
                  <table className="w-full text-[10px] font-mono">
                    <thead className="text-slate-400 border-b border-slate-800">
                      <tr>
                        <th className="text-left py-1">엔진</th>
                        <th className="text-left py-1">패턴</th>
                        <th className="text-right py-1">시간</th>
                        <th className="text-right py-1">도구</th>
                        <th className="text-right py-1">H15/린트</th>
                      </tr>
                    </thead>
                    <tbody>
                      {abRecords.map((r) => (
                        <tr key={r.id} className="border-b border-slate-900 text-slate-200">
                          <td className="py-1 font-semibold text-indigo-300">{r.engine}</td>
                          <td className="py-1 truncate max-w-[120px]">{r.metrics.routePattern}</td>
                          <td className="py-1 text-right">{(r.metrics.durationMs / 1000).toFixed(1)}s</td>
                          <td className="py-1 text-right">{r.metrics.toolCallCount}</td>
                          <td className="py-1 text-right">{r.metrics.lintBlocks}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                ) : (
                  <div className="text-[11px] text-slate-500">실행 이력이 쌓이면 여기에 비교표가 표시됩니다.</div>
                )}
              </div>

              <div className="rounded border border-slate-800 bg-slate-950 p-2">
                <div className="text-[11px] font-semibold text-sky-300 mb-1">KernelEffect 5종 로그 ({effects.length})</div>
                <div className="max-h-40 overflow-auto space-y-1 font-mono text-[10px]">
                  {effects.slice(-20).map((e, i) => (
                    <div key={i} className="rounded bg-slate-900 px-2 py-1 text-slate-300">
                      <span className="text-sky-400 font-semibold">{e.type}</span>{" "}
                      <span className="text-slate-400">{JSON.stringify(e.payload).slice(0, 140)}</span>
                    </div>
                  ))}
                </div>
              </div>

              <div className="rounded border border-slate-800 bg-slate-950 p-2">
                <div className="flex items-center gap-1 text-[11px] font-semibold text-indigo-300 mb-1">
                  <Terminal className="h-3.5 w-3.5" /> A2A · MCP 트레이스 ({traces.length})
                </div>
                <div className="max-h-60 overflow-auto space-y-1 font-mono text-[10px]">
                  {traces.slice(-30).map((t, i) => (
                    <div key={i} className="rounded bg-slate-900 px-2 py-1 text-slate-300 break-all">
                      <span className="text-indigo-300 font-semibold">{t.kind}</span>{" "}
                      <span>{JSON.stringify(t).slice(0, 180)}</span>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}
        </aside>
      </div>
    </div>
  );
};
