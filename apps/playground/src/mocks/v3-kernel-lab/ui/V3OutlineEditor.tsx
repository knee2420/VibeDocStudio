import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useStore } from "zustand";
import { Check, Lock, Plus, RotateCcw, Save, Sparkles, Unlock, X } from "lucide-react";
import type { OutlineNode, ViewMode } from "@vibe/outliner/core";
import {
  OutlineBoard,
  OutlineEditorProvider,
  OutlineHeader,
  OutlineTree,
  createOutlineEditorStore,
  useOutlineView,
  type OutlineHost,
} from "@vibe/outliner/editor";

import {
  buildVaultRawUrl,
  saveVaultFile,
  type V3EngineId,
  type V3StagedProposal,
} from "../model/v3KernelClient";

interface ParsedOutlineDoc {
  readonly version: string;
  readonly id: string;
  readonly title: string;
  readonly defaultView: ViewMode;
  readonly rootNodes: OutlineNode[];
  readonly extraMeta: Record<string, unknown>;
}

function normalizeNode(raw: Record<string, unknown>): OutlineNode {
  const childrenRaw = Array.isArray(raw.children) ? raw.children : [];
  const node: OutlineNode = {
    id: String(raw.id ?? Math.random().toString(36).slice(2, 10)),
    text: String(raw.text ?? raw.content ?? ""),
    isFolded: Boolean(raw.isFolded ?? raw.collapsed ?? false),
    children: childrenRaw
      .filter((c): c is Record<string, unknown> => Boolean(c && typeof c === "object"))
      .map(normalizeNode),
  };
  if (raw.note !== undefined) (node as unknown as Record<string, unknown>).note = raw.note;
  if (raw.completed !== undefined) (node as unknown as Record<string, unknown>).completed = Boolean(raw.completed);
  if (raw.completedAt !== undefined) (node as unknown as Record<string, unknown>).completedAt = raw.completedAt;
  if (raw.nodeType !== undefined) (node as unknown as Record<string, unknown>).nodeType = raw.nodeType;
  if (raw.viewMode !== undefined) (node as unknown as Record<string, unknown>).viewMode = raw.viewMode;
  if (raw.file !== undefined) (node as unknown as Record<string, unknown>).file = raw.file;
  return node;
}

function parseToOutlineDoc(rawJson: Record<string, unknown> | undefined, fallbackTitle: string): ParsedOutlineDoc {
  if (!rawJson) {
    return { version: "1.0.0", id: "outline", title: fallbackTitle, defaultView: "bullets", rootNodes: [], extraMeta: {} };
  }
  const title = String(rawJson.title ?? fallbackTitle);
  const defaultView: ViewMode = rawJson.defaultView === "board" ? "board" : "bullets";
  const version = String(rawJson.version ?? "1.0.0");
  const id = String(rawJson.id ?? fallbackTitle);

  let rootNodes: OutlineNode[] = [];
  if (Array.isArray(rawJson.rootNodes)) {
    rootNodes = rawJson.rootNodes
      .filter((n): n is Record<string, unknown> => Boolean(n && typeof n === "object"))
      .map(normalizeNode);
  } else if (Array.isArray(rawJson.nodes)) {
    rootNodes = rawJson.nodes
      .filter((n): n is Record<string, unknown> => Boolean(n && typeof n === "object"))
      .map(normalizeNode);
  } else if (rawJson.nodes && typeof rawJson.nodes === "object" && Array.isArray(rawJson.rootIds)) {
    const map = rawJson.nodes as Record<string, Record<string, unknown>>;
    const build = (nid: string): OutlineNode => {
      const item = map[nid] ?? { id: nid, text: "" };
      const cids = Array.isArray(item.children) ? (item.children as string[]) : [];
      return normalizeNode({
        ...item,
        id: item.id ?? nid,
        children: cids.filter((c) => Boolean(map[c])).map(build),
      });
    };
    rootNodes = (rawJson.rootIds as string[]).filter((r) => Boolean(map[r])).map(build);
  }

  const extraMeta: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(rawJson)) {
    if (!["version", "id", "title", "defaultView", "rootNodes", "nodes", "rootIds"].includes(k)) {
      extraMeta[k] = v;
    }
  }
  return { version, id, title, defaultView, rootNodes, extraMeta };
}

function serializeOutlineDoc(doc: ParsedOutlineDoc): string {
  return (
    JSON.stringify(
      {
        ...doc.extraMeta,
        version: doc.version,
        id: doc.id,
        title: doc.title,
        defaultView: doc.defaultView,
        rootNodes: doc.rootNodes,
      },
      null,
      2
    ) + "\n"
  );
}

function collectNodeTexts(nodes: readonly OutlineNode[], targetIds: ReadonlySet<string>, out: Map<string, string>): void {
  for (const n of nodes) {
    if (targetIds.has(n.id)) out.set(n.id, n.text || "(빈 불릿)");
    if (n.children.length > 0) collectNodeTexts(n.children, targetIds, out);
  }
}

const V3OutlineBody: React.FC = () => {
  const { view } = useOutlineView();
  return view === "board" ? <OutlineBoard /> : <OutlineTree />;
};

export interface OutlineSelectionPayload {
  readonly path: string;
  readonly nodeIds: string[];
  readonly label: string;
  readonly preview: string;
}

export interface V3OutlineEditorProps {
  readonly engine: V3EngineId;
  readonly vaultRoot: string;
  readonly path: string;
  readonly rawJson?: Record<string, unknown>;
  readonly lockedNodeIds: readonly string[];
  readonly onSetLockedNodeIds: (nodeIds: string[]) => void;
  readonly onAttachSelectionToAi: (payload: OutlineSelectionPayload, alsoLockScope: boolean) => void;
  readonly onSelectionChange?: (payload: OutlineSelectionPayload | null) => void;
  readonly onOpenLinkTarget: (targetPath: string) => void;
  readonly proposals: readonly V3StagedProposal[];
  readonly onApproveProposal: (proposalId: string) => void;
  readonly onRejectProposal: (proposalId: string) => void;
  readonly onUndoBatch: (batchId: string) => void;
}

export const V3OutlineEditor: React.FC<V3OutlineEditorProps> = ({
  engine,
  vaultRoot,
  path,
  rawJson,
  lockedNodeIds,
  onSetLockedNodeIds,
  onAttachSelectionToAi,
  onSelectionChange,
  onOpenLinkTarget,
  proposals,
  onApproveProposal,
  onRejectProposal,
  onUndoBatch,
}) => {
  const [doc, setDoc] = useState<ParsedOutlineDoc>(() => parseToOutlineDoc(rawJson, path));
  const [saveState, setSaveState] = useState<"saved" | "saving" | "error">("saved");
  const docRef = useRef<ParsedOutlineDoc>(doc);
  docRef.current = doc;
  const saveTimerRef = useRef<number | null>(null);
  const hostContainerRef = useRef<HTMLDivElement>(null);
  const pressedIdsRef = useRef<string[]>([]);

  useEffect(() => {
    const parsed = parseToOutlineDoc(rawJson, path);
    docRef.current = parsed;
    setDoc(parsed);
    setSaveState("saved");
  }, [rawJson, path]);

  const scheduleSave = useCallback(
    (nextDoc: ParsedOutlineDoc) => {
      if (!vaultRoot || !path) return;
      setSaveState("saving");
      if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current);
      saveTimerRef.current = window.setTimeout(() => {
        void saveVaultFile(engine, vaultRoot, path, serializeOutlineDoc(nextDoc))
          .then(() => setSaveState("saved"))
          .catch(() => setSaveState("error"));
      }, 350);
    },
    [engine, vaultRoot, path]
  );

  useEffect(() => {
    return () => {
      if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current);
    };
  }, []);

  const scheduleSaveRef = useRef(scheduleSave);
  scheduleSaveRef.current = scheduleSave;

  const store = useMemo(
    () =>
      createOutlineEditorStore({
        getRoots: () => docRef.current.rootNodes,
        commitRoots: (nextRoots) => {
          const updated: ParsedOutlineDoc = { ...docRef.current, rootNodes: nextRoots };
          docRef.current = updated;
          setDoc(updated);
          scheduleSaveRef.current(updated);
        },
        setDefaultView: (view) => {
          const updated: ParsedOutlineDoc = { ...docRef.current, defaultView: view };
          docRef.current = updated;
          setDoc(updated);
          scheduleSaveRef.current(updated);
        },
      }),
    []
  );

  useEffect(() => {
    store.getState().resetView();
  }, [path, store]);

  const focusedNodeId = useStore(store, (s) => s.focusedNodeId);
  const activeRootId = useStore(store, (s) => s.activeRootId);
  const selectedNodeIds = useStore(store, (s) => s.selectedNodeIds);

  const buildPayloadFromIds = useCallback(
    (ids: readonly string[]): OutlineSelectionPayload | null => {
      const unique = Array.from(new Set(ids.filter(Boolean)));
      if (unique.length === 0) return null;
      const texts = new Map<string, string>();
      collectNodeTexts(docRef.current.rootNodes, new Set(unique), texts);
      const firstText = (texts.get(unique[0]) ?? unique[0]).slice(0, 28);
      const label = unique.length > 1 ? `${firstText} 외 ${unique.length - 1}개` : firstText;
      const preview = unique.map((id) => `[${id}] ${texts.get(id) ?? ""}`).join("\n");
      return { path, nodeIds: unique, label, preview };
    },
    [path]
  );

  const onSelectionChangeRef = useRef(onSelectionChange);
  onSelectionChangeRef.current = onSelectionChange;

  useEffect(() => {
    const activeIds =
      selectedNodeIds.length > 0
        ? selectedNodeIds
        : focusedNodeId
          ? [focusedNodeId]
          : activeRootId
            ? [activeRootId]
            : [];
    onSelectionChangeRef.current?.(buildPayloadFromIds(activeIds));
  }, [activeRootId, buildPayloadFromIds, focusedNodeId, selectedNodeIds]);

  const effectiveIds = useMemo(() => {
    if (selectedNodeIds.length > 0) return selectedNodeIds;
    if (focusedNodeId) return [focusedNodeId];
    if (activeRootId) return [activeRootId];
    return [];
  }, [activeRootId, focusedNodeId, selectedNodeIds]);

  const snapshotSelection = () => {
    const st = store.getState();
    pressedIdsRef.current =
      st.selectedNodeIds.length > 0
        ? [...st.selectedNodeIds]
        : st.focusedNodeId
          ? [st.focusedNodeId]
          : st.activeRootId
            ? [st.activeRootId]
            : [];
  };

  const resolveClickedIds = (): string[] => {
    const ids = pressedIdsRef.current.length > 0 ? pressedIdsRef.current : effectiveIds;
    pressedIdsRef.current = [];
    return ids;
  };

  const host = useMemo<OutlineHost>(
    () => ({
      confirm: async (msg) => window.confirm(msg),
      copyNodeLink: async (nodeId) => {
        await navigator.clipboard?.writeText(`${path}#node:${nodeId}`).catch(() => {});
      },
      exportText: (fileName, text) => {
        const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = fileName;
        a.click();
        URL.revokeObjectURL(url);
      },
      getPortalRoot: () => hostContainerRef.current ?? document.body,
      openLink: (link) => {
        const cleaned = link.replace(/^\[\[|\]\]$/g, "").split("|")[0].split("#")[0].trim();
        if (cleaned) onOpenLinkTarget(cleaned);
      },
      nodeMenuItems: (nodeId) => [
        {
          label: "✨ AI 컨텍스트로 첨부 (@불릿)",
          run: () => {
            const p = buildPayloadFromIds([nodeId]);
            if (p) onAttachSelectionToAi(p, false);
          },
        },
        {
          label: lockedNodeIds.includes(nodeId) ? "🔓 AI outlineScope 잠금 해제" : "🔒 이 불릿을 AI outlineScope로 잠금",
          run: () =>
            onSetLockedNodeIds(
              lockedNodeIds.includes(nodeId) ? lockedNodeIds.filter((id) => id !== nodeId) : [nodeId]
            ),
        },
      ],
      files: {
        resolveUrl: (target) => (vaultRoot ? buildVaultRawUrl(engine, vaultRoot, target) : null),
        open: (target) => onOpenLinkTarget(target),
        pick: async () => null,
        importFiles: async () => [],
        displayOf: () => "small",
      },
    }),
    [buildPayloadFromIds, engine, lockedNodeIds, onAttachSelectionToAi, onOpenLinkTarget, onSetLockedNodeIds, path, vaultRoot]
  );

  const relevantProposals = proposals.filter((p) => p.target === path || p.target.endsWith(path));

  return (
    <div
      ref={hostContainerRef}
      className="obs-outliner-surface relative flex h-full flex-col bg-(--obs-bg-primary) text-(--obs-text-normal) select-text"
    >
      {/* 상단 상태 · 선택 영역 → AI 컨텍스트 액션 바 */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 bg-slate-900/75 px-3 py-1.5 text-[11px] select-none">
        <div className="flex items-center gap-2 min-w-0">
          <span className="font-mono text-slate-400 truncate max-w-[180px]" title={path}>
            {path}
          </span>
          <span
            className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] ${
              saveState === "saving"
                ? "bg-amber-500/20 text-amber-300"
                : saveState === "error"
                  ? "bg-rose-500/20 text-rose-300"
                  : "bg-emerald-500/15 text-emerald-300"
            }`}
          >
            <Save className="h-2.5 w-2.5" />
            {saveState === "saving" ? "저장 중..." : saveState === "error" ? "저장 실패" : "자동 저장됨"}
          </span>
        </div>

        <div data-outline-tree="" className="flex items-center gap-1.5 shrink-0">
          {effectiveIds.length > 0 ? (
            <>
              <button
                type="button"
                onMouseDown={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  snapshotSelection();
                }}
                onClick={(e) => {
                  e.stopPropagation();
                  const p = buildPayloadFromIds(resolveClickedIds());
                  if (p) onAttachSelectionToAi(p, false);
                }}
                className="inline-flex items-center gap-1 rounded bg-indigo-600/85 px-2 py-0.5 text-[10px] font-medium text-white hover:bg-indigo-500 cursor-pointer"
                title="선택한 불릿을 우측 Chat 컨텍스트 칩으로 추가"
              >
                <Sparkles className="h-3 w-3" />
                AI 컨텍스트 추가 ({effectiveIds.length})
              </button>
              <button
                type="button"
                onMouseDown={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  snapshotSelection();
                }}
                onClick={(e) => {
                  e.stopPropagation();
                  const ids = resolveClickedIds();
                  const p = buildPayloadFromIds(ids);
                  if (p) onAttachSelectionToAi(p, true);
                }}
                className="inline-flex items-center gap-1 rounded border border-indigo-400/50 bg-indigo-500/20 px-2 py-0.5 text-[10px] text-indigo-200 hover:bg-indigo-500/30 cursor-pointer"
                title="선택 영역을 컨텍스트에 추가하고 AI 편집 범위(outlineScope)도 이 불릿들로 잠금"
              >
                <Lock className="h-3 w-3" />
                범위 잠금+첨부
              </button>
            </>
          ) : null}

          {lockedNodeIds.length > 0 ? (
            <button
              type="button"
              onClick={() => onSetLockedNodeIds([])}
              className="inline-flex items-center gap-1 rounded-full bg-amber-500/20 border border-amber-400/50 px-2 py-0.5 text-[10px] text-amber-200 hover:bg-amber-500/30"
              title={`잠긴 노드: ${lockedNodeIds.join(", ")} (클릭 해제)`}
            >
              <Unlock className="h-3 w-3" />
              잠금 {lockedNodeIds.length}개 해제
            </button>
          ) : null}
        </div>
      </div>

      {/* Staged Proposal 승인/거부/Undo 배너 */}
      {relevantProposals.length > 0 ? (
        <div className="border-b border-amber-500/30 bg-amber-500/10 p-2.5 space-y-2 max-h-56 overflow-auto">
          {relevantProposals.map((prop) => (
            <div key={prop.proposalId} className="rounded-md border border-amber-400/35 bg-slate-900/95 p-2 text-xs">
              <div className="flex items-center justify-between gap-2">
                <div className="font-medium text-amber-200">
                  [Staged 제안 · {prop.proposalId}] {prop.summary}
                </div>
                <span className="text-[10px] uppercase px-1.5 py-0.5 rounded bg-slate-800 text-slate-300">
                  {prop.status ?? "proposed"} ({prop.opCount} ops)
                </span>
              </div>
              {prop.ops && prop.ops.length > 0 ? (
                <pre className="mt-1.5 max-h-24 overflow-auto rounded bg-slate-950 p-2 text-[10px] text-slate-300 font-mono">
                  {JSON.stringify(prop.ops, null, 2)}
                </pre>
              ) : null}
              <div className="mt-2 flex items-center gap-2">
                {(prop.status ?? "proposed") === "proposed" ? (
                  <>
                    <button
                      type="button"
                      onClick={() => onApproveProposal(prop.proposalId)}
                      className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-emerald-500"
                    >
                      <Check className="h-3 w-3" /> 승인 반영 (Apply)
                    </button>
                    <button
                      type="button"
                      onClick={() => onRejectProposal(prop.proposalId)}
                      className="inline-flex items-center gap-1 rounded bg-slate-700 px-2.5 py-1 text-[11px] text-slate-200 hover:bg-slate-600"
                    >
                      <X className="h-3 w-3" /> 거부 (Reject)
                    </button>
                  </>
                ) : null}
                {prop.status === "applied" && prop.batchId ? (
                  <button
                    type="button"
                    onClick={() => onUndoBatch(prop.batchId!)}
                    className="inline-flex items-center gap-1 rounded bg-indigo-600 px-2.5 py-1 text-[11px] text-white hover:bg-indigo-500"
                  >
                    <RotateCcw className="h-3 w-3" /> Undo ({prop.batchId})
                  </button>
                ) : null}
              </div>
            </div>
          ))}
        </div>
      ) : null}

      {/* 정품 @vibe/outliner/editor 본체 */}
      <div className="flex-1 min-h-0 overflow-auto px-5 py-4 pb-16">
        <OutlineEditorProvider
          store={store}
          host={host}
          rootNodes={doc.rootNodes}
          defaultView={doc.defaultView}
        >
          <OutlineHeader
            rootTitle={doc.title}
            onUpdateRootTitle={(newTitle) => {
              const updated: ParsedOutlineDoc = { ...docRef.current, title: newTitle };
              docRef.current = updated;
              setDoc(updated);
              scheduleSave(updated);
            }}
          />
          <V3OutlineBody />
        </OutlineEditorProvider>
      </div>

      {/* 다중 선택 시 하단 플로팅 AI 컨텍스트 첨부 바 (v2 감각 그대로) */}
      {selectedNodeIds.length > 0 ? (
        <div className="pointer-events-none absolute inset-x-0 bottom-14 z-20 flex justify-center">
          <div
            data-outline-tree=""
            className="pointer-events-auto flex items-center gap-2 rounded-full border border-indigo-400/50 bg-slate-900/95 px-3 py-1.5 shadow-xl backdrop-blur text-xs select-none"
          >
            <span className="text-[11px] font-medium text-indigo-200">
              {selectedNodeIds.length}개 불릿 선택됨
            </span>
            <button
              type="button"
              onMouseDown={(e) => {
                e.preventDefault();
                e.stopPropagation();
                snapshotSelection();
              }}
              onClick={(e) => {
                e.stopPropagation();
                const p = buildPayloadFromIds(resolveClickedIds());
                if (p) onAttachSelectionToAi(p, false);
              }}
              className="inline-flex items-center gap-1 rounded-full bg-indigo-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-indigo-500 cursor-pointer"
            >
              <Plus className="h-3 w-3" /> AI 컨텍스트 추가
            </button>
            <button
              type="button"
              onMouseDown={(e) => {
                e.preventDefault();
                e.stopPropagation();
                snapshotSelection();
              }}
              onClick={(e) => {
                e.stopPropagation();
                const p = buildPayloadFromIds(resolveClickedIds());
                if (p) onAttachSelectionToAi(p, true);
              }}
              className="inline-flex items-center gap-1 rounded-full border border-amber-400/50 bg-amber-500/20 px-2.5 py-1 text-[11px] font-medium text-amber-200 hover:bg-amber-500/30 cursor-pointer"
            >
              <Lock className="h-3 w-3" /> 이 선택만 수정 잠금+첨부
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
};
