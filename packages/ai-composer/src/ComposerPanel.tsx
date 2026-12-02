import React from "react";
import {
  Bot,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  CircleDashed,
  Cpu,
  Eye,
  FileText,
  Hand,
  Loader2,
  MessageSquarePlus,
  Paperclip,
  Search,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Terminal,
  XCircle,
  Zap,
} from "lucide-react";

import { isAttachableDrag, readContextDrag } from "@vibe/ai-kernel";
import type {
  AiRuntime,
  ComposerItem,
  ComposerSessionController,
  ContextRef,
  EngineStatus,
  PermissionMode,
} from "@vibe/ai-kernel";
import {
  AiSurfaceProvider,
  ContextChip,
  EntityChip,
  MarkdownText,
  PromptInput,
  useComposerState,
  type AiSurfaceValue,
  type AssetCardSummary,
} from "@vibe/ai-react";

export interface ComposerSuggestion {
  label: string;
  prompt: string;
}

export interface ComposerPanelProps {
  runtime: AiRuntime;
  controller: ComposerSessionController;
  /** 매 메시지에 붙는 배경 정보 (열린 문서 등). 칩을 눌러 끌 수 있다. */
  autoContexts: ContextRef[];
  /** 첨부 제안 (현재 캔버스 선택 등) — 눌러야 첨부된다. */
  suggestedContexts?: ContextRef[];
  engines: EngineStatus | null;
  enginesError?: string | null;
  onChangeEngine(provider: string, model: string): void;
  suggestions?: ComposerSuggestion[];
  /** 헤더 오른쪽에 끼울 버튼 (AI 설정 · 패널 접기 등). */
  headerActions?: React.ReactNode;
  /**
   * 입력창 위 설정바 — 오래 걸어 두는 세팅(자료 · 범위). 이것을 주면 자동 첨부 칩은 입력창에 그리지 않는다
   * (입력창은 보내면 비워지는 일회용 칸: @멘션 · /스킬 · 이번 메시지의 선택).
   */
  settingsBar?: React.ReactNode;
  /** 📌 고정할 수 있는 첨부 / 고정 동작 (입력창 칩 → 설정바 범위) */
  pinnable?(ref: ContextRef): boolean;
  onPinContext?(ref: ContextRef): void;
  /** 이미 고정된 첨부인가 (📌 을 채워 보이고, 다시 누르면 해제) */
  isPinned?(ref: ContextRef): boolean;
  /** 보내기 직전에 첨부를 고친다 (이번 메시지의 범위 확정 등). */
  onBeforeSend?(text: string, contexts: ContextRef[]): ContextRef[];
  /** `+` 파일 피커 · 클립보드 붙여넣기 · OS 외부 드래그 앤 드롭으로 받은 파일을 첨부 컨텍스트로 변환. */
  onAttachFiles?(files: File[]): Promise<ContextRef[]> | ContextRef[];
  /** `+` 메뉴에서 폴더 첨부를 눌렀을 때 커스텀 동작 (생략 시 `@` 폴더 멘션 열기). */
  onOpenFolderPicker?(): void;
  /** 채팅 답변 속 `<<resource:...>>` 배지 클릭 시 페어 탭으로 열고 하이라이트. */
  onOpenResource?(rawTag: string): void;
  /** 헤더 아래 · 대화 스레드 위에 붙는 인라인 위젯 (예: AG-UI 양식 추천 깔때기). */
  topBanner?: React.ReactNode;
  /** 채팅 답변 속 `<<agui:asset-picks:...>>` 카드의 [미리보기] 클릭 핸들러. */
  onPreviewAsset?(assetId: string): void;
  /** 채팅 답변 속 `<<agui:asset-picks:...>>` 카드의 [뼈대 꽂기] 클릭 핸들러. */
  onInsertAssetSkeleton?(assetId: string): void;
  /** 에셋 ID 를 AG-UI 카드 표시용 요약으로 변환. */
  resolveAssetCard?(assetId: string): AssetCardSummary | null;
}

const MODE_META: Record<PermissionMode, { label: string; icon: React.ComponentType<{ className?: string }>; hint: string }> = {
  "auto-stage": { label: "자동 제출", icon: ShieldCheck, hint: "변경안은 Staged 대기열로 자동 제출, 직접 쓰기만 확인" },
  ask: { label: "매번 확인", icon: Hand, hint: "문서 변경안을 낼 때마다 승인 요청" },
  plan: { label: "계획만", icon: Eye, hint: "읽기 · 화면 조작만 하고 문서는 바꾸지 않음" },
};

const STATUS_LABEL: Record<string, string> = {
  connecting: "연결 중…",
  streaming: "응답 중…",
  running_tools: "도구 실행 중…",
  awaiting_approval: "승인 대기",
};

/** 오른쪽 작업 패널의 AI Composer — 대화 · 도구 호출 카드 · 권한 모드 · 엔진 선택. */
export const ComposerPanel: React.FC<ComposerPanelProps> = ({
  runtime,
  controller,
  autoContexts,
  suggestedContexts = [],
  engines,
  enginesError,
  onChangeEngine,
  suggestions = [],
  headerActions,
  settingsBar,
  pinnable,
  onPinContext,
  isPinned,
  onBeforeSend,
  onAttachFiles,
  onOpenFolderPicker,
  onOpenResource,
  topBanner,
  onPreviewAsset,
  onInsertAssetSkeleton,
  resolveAssetCard,
}) => {
  const send = (text: string, contexts: ContextRef[]) => void controller.send(text, onBeforeSend ? onBeforeSend(text, contexts) : contexts);
  const state = useComposerState(controller);
  const scrollRef = React.useRef<HTMLDivElement>(null);
  const stickRef = React.useRef(true);
  const busy = state.status !== "idle";
  const surface = React.useMemo<AiSurfaceValue>(
    () => ({
      runtime,
      attach: (refs) => controller.attach(refs),
      openResource: onOpenResource,
      previewAsset: onPreviewAsset,
      insertAssetSkeleton: onInsertAssetSkeleton,
      resolveAssetCard,
    }),
    [runtime, controller, onOpenResource, onPreviewAsset, onInsertAssetSkeleton, resolveAssetCard]
  );
  // 패널 전체가 놓는 곳 — 자식 요소를 오가며 생기는 dragenter/leave 짝을 세어 깜빡임을 막는다.
  const [dropping, setDropping] = React.useState(false);
  const dragDepth = React.useRef(0);
  const isExternalFileDrag = (dt: DataTransfer | null) =>
    Boolean(onAttachFiles && dt && Array.from(dt.types).includes("Files"));
  const canDrop = (dt: DataTransfer | null) => isAttachableDrag(dt, runtime) || isExternalFileDrag(dt);
  const dropHandlers = {
    onDragEnter: (e: React.DragEvent) => {
      if (!canDrop(e.dataTransfer)) return;
      e.preventDefault();
      dragDepth.current += 1;
      setDropping(true);
    },
    onDragOver: (e: React.DragEvent) => {
      if (!canDrop(e.dataTransfer)) return;
      e.preventDefault();
      // 출처가 허용한 효과와 맞춰야 drop 이 일어난다 (캔버스 블록 핸들은 재배치용이라 move 만 허용).
      const allowed = e.dataTransfer.effectAllowed;
      e.dataTransfer.dropEffect = allowed === "move" ? "move" : allowed === "link" ? "link" : "copy";
    },
    onDragLeave: () => {
      dragDepth.current = Math.max(0, dragDepth.current - 1);
      if (dragDepth.current === 0) setDropping(false);
    },
    onDrop: (e: React.DragEvent) => {
      dragDepth.current = 0;
      setDropping(false);
      if (isAttachableDrag(e.dataTransfer, runtime)) {
        e.preventDefault(); // 입력창에 텍스트로 붙는 기본 동작 막기
        const refs = readContextDrag(e.dataTransfer, runtime);
        if (refs.length) controller.attach(refs);
        return;
      }
      if (onAttachFiles && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
        e.preventDefault();
        const files = Array.from(e.dataTransfer.files);
        void Promise.resolve(onAttachFiles(files)).then((refs) => {
          if (refs.length) controller.attach(refs);
        });
      }
    },
  };

  React.useEffect(() => {
    const el = scrollRef.current;
    if (el && stickRef.current) el.scrollTop = el.scrollHeight;
  }, [state.items]);

  // 패널을 접어 둔(숨긴) 동안 온 답은 맨 아래로 내릴 수 없다 — 다시 보일 때 끝을 따라가던 중이면 맨 아래로.
  React.useEffect(() => {
    const el = scrollRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    let shown = el.clientHeight > 0;
    const ro = new ResizeObserver(() => {
      const now = el.clientHeight > 0;
      if (now && !shown && stickRef.current) el.scrollTop = el.scrollHeight;
      shown = now;
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  return (
    <AiSurfaceProvider value={surface}>
    <div data-testid="ai-composer-panel" className="relative flex flex-col h-full min-h-0 bg-white" {...dropHandlers}>
      {dropping && (
        <div
          data-testid="composer-drop-overlay"
          className="absolute inset-1.5 z-40 rounded-xl border-2 border-dashed border-indigo-400 bg-indigo-50/95 backdrop-blur-[2px] flex flex-col items-center justify-center gap-1.5 pointer-events-none"
        >
          <Paperclip className="w-6 h-6 text-indigo-500" />
          <div className="text-[13px] font-bold text-indigo-900">여기에 놓아 첨부</div>
          <div className="text-[11px] text-indigo-700 text-center px-6 leading-relaxed">
            입력창에 <span className="font-mono font-bold">@이름</span> 이 들어갑니다. 칩의 <b>대상</b> · <b>참조</b> 를 눌러 역할을 바꿀 수 있어요.
          </div>
        </div>
      )}
      <ComposerHeader
        state={state}
        engines={engines}
        enginesError={enginesError}
        onChangeEngine={onChangeEngine}
        onMode={(m) => controller.setMode(m)}
        onNew={() => void controller.newSession()}
        actions={headerActions}
      />

      {topBanner}

      <div
        ref={scrollRef}
        onScroll={(e) => {
          const el = e.currentTarget;
          stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
        }}
        className="flex-1 min-h-0 overflow-y-auto px-3.5 py-3 space-y-2.5 select-text"
      >
        {state.items.length === 0 ? (
          <EmptyState suggestions={suggestions} onPick={(p) => send(p, autoContexts)} />
        ) : (
          state.items.map((item) => (
            <ThreadItem key={item.id} item={item} onApprove={(id) => controller.approve(id)} onDeny={(id) => controller.deny(id)} />
          ))
        )}
        {busy && (
          <div className="flex items-center gap-1.5 text-[11px] text-slate-400 pl-1">
            <Loader2 className="w-3 h-3 animate-spin" />
            {STATUS_LABEL[state.status] ?? "실행 중…"}
          </div>
        )}
      </div>

      <div className="px-3 pb-3 pt-1.5 border-t border-slate-100 bg-slate-50/60">
        {state.queue.length > 0 && (
          <div className="mb-1.5 text-[10.5px] text-slate-500">대기열 {state.queue.length}건 — 현재 실행이 끝나면 순서대로 보냅니다</div>
        )}
        {settingsBar}
        <PromptInput
          runtime={runtime}
          slashSurface="composer"
          autoContexts={autoContexts}
          suggestedContexts={suggestedContexts}
          hideAutoChips={Boolean(settingsBar)}
          pinnable={pinnable}
          onPinContext={onPinContext}
          isPinned={isPinned}
          busy={busy}
          draft={state.draft}
          inbox={state.inbox}
          onSubmit={(text, contexts) => send(text, contexts)}
          onStop={() => controller.stop()}
          onAttachFiles={onAttachFiles}
          onOpenFolderPicker={onOpenFolderPicker}
        />
      </div>
    </div>
    </AiSurfaceProvider>
  );
};

// --- 헤더 ---------------------------------------------------------------------------

const ComposerHeader: React.FC<{
  state: ReturnType<typeof useComposerState>;
  engines: EngineStatus | null;
  enginesError?: string | null;
  onChangeEngine(provider: string, model: string): void;
  onMode(mode: PermissionMode): void;
  onNew(): void;
  actions?: React.ReactNode;
}> = ({ state, engines, enginesError, onChangeEngine, onMode, onNew, actions }) => {
  const current = state.engine ?? engines?.composer ?? null;
  const providers: { id: string; label: string }[] = [
    { id: "agy_cli", label: "agy CLI" },
    { id: "google_api", label: "Google API" },
  ];
  const models = current ? engines?.models?.[current.provider] ?? [] : [];
  const offline = engines ? !engines.externalLlmEnabled : false;
  const warm = engines && current ? engines.warmPool?.[current.model] : undefined;
  const ModeIcon = MODE_META[state.mode].icon;
  // S4 슬러지 해소: 엔진 · 모델 · 권한 모드 같은 기술 선택은 기본으로 접어 둔다 (똑똑한 기본값이 이미 있음).
  // 요약 한 줄만 보이고, 바꾸고 싶은 사람만 펼친다. 연결 오류가 있으면 저절로 펼친다.
  const [showEngine, setShowEngine] = React.useState(false);
  const currentModelName = models.find((m) => m.id === current?.model)?.name ?? current?.model ?? "기본 엔진";

  return (
    <div className="px-3 py-2 border-b border-slate-200 bg-white shrink-0 space-y-1.5">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 min-w-0">
          <span className="w-6 h-6 rounded-lg bg-[#f4f4f5] border border-[#e4e4e7] flex items-center justify-center shrink-0">
            <Sparkles className="w-3.5 h-3.5 text-[#18181b]" />
          </span>
          <span className="text-[13px] font-bold text-[#18181b]">AI 도우미</span>
          {state.sessionId && <span className="text-[10px] font-mono text-slate-400 truncate">{state.sessionId.slice(-6)}</span>}
        </div>
        <div className="flex items-center gap-0.5 shrink-0">
          <button
            type="button"
            data-testid="composer-new-session"
            onClick={onNew}
            title="새 대화"
            className="p-1 rounded hover:bg-slate-100 text-slate-500 cursor-pointer"
          >
            <MessageSquarePlus className="w-4 h-4" />
          </button>
          {actions}
        </div>
      </div>

      <button
        type="button"
        data-testid="composer-engine-toggle"
        onClick={() => setShowEngine((v) => !v)}
        aria-expanded={showEngine || Boolean(enginesError)}
        title="AI 도우미가 쓰는 AI 엔진과 반영 방식 — 바꿀 때만 펼치세요"
        className="w-full flex items-center gap-1 text-[10.5px] text-slate-500 hover:text-slate-800 cursor-pointer"
      >
        <ModeIcon className="w-3 h-3 shrink-0" />
        <span className="truncate">
          {MODE_META[state.mode].label} · {offline ? "오프라인" : currentModelName}
        </span>
        <span className="ml-auto shrink-0">{showEngine ? "접기 ▴" : "바꾸기 ▾"}</span>
      </button>

      {(showEngine || enginesError) && (
      <div className="flex items-center gap-1.5 text-[11px]">
        {offline ? (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-amber-50 text-amber-800 border border-amber-200">
            <CircleDashed className="w-3 h-3" /> 오프라인 엔진 (VIBE_EXTERNAL_LLM=0)
          </span>
        ) : (
          <>
            <select
              data-testid="composer-engine-provider"
              value={current?.provider ?? "agy_cli"}
              onChange={(e) => {
                const provider = e.target.value;
                const first = engines?.models?.[provider]?.[0]?.id;
                if (first) onChangeEngine(provider, first);
              }}
              className="h-6 rounded-md border border-slate-200 bg-slate-50 px-1.5 text-[11px] text-slate-700 cursor-pointer"
              title="실행 엔진 (AI 설정의 1순위 엔진과 같은 값)"
            >
              {providers.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label}
                </option>
              ))}
            </select>
            <select
              data-testid="composer-engine-model"
              value={current?.model ?? ""}
              onChange={(e) => current && onChangeEngine(current.provider, e.target.value)}
              className="h-6 min-w-0 flex-1 rounded-md border border-slate-200 bg-slate-50 px-1.5 text-[11px] text-slate-700 cursor-pointer"
              title="모델"
            >
              {current && !models.some((m) => m.id === current.model) && <option value={current.model}>{current.model}</option>}
              {models.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
            </select>
            <span
              title={
                current?.provider !== "agy_cli"
                  ? "API 엔진"
                  : warm?.ready
                    ? `예열된 agy 프로세스 ${warm.ready}개 대기 중 — 기동 지연 없음`
                    : "agy 예열 중"
              }
              className={`inline-flex items-center gap-0.5 px-1.5 h-6 rounded-md border ${
                current?.provider !== "agy_cli"
                  ? "border-slate-200 text-slate-400"
                  : warm?.ready
                    ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                    : "border-slate-200 text-slate-400"
              }`}
            >
              {current?.provider === "agy_cli" ? <Zap className="w-3 h-3" /> : <Cpu className="w-3 h-3" />}
            </span>
          </>
        )}
        <div className="relative group">
          <select
            data-testid="composer-mode"
            value={state.mode}
            onChange={(e) => onMode(e.target.value as PermissionMode)}
            className="h-6 rounded-md border border-slate-200 bg-slate-50 pl-5 pr-1 text-[11px] text-slate-700 cursor-pointer appearance-none"
            title={MODE_META[state.mode].hint}
          >
            {(Object.keys(MODE_META) as PermissionMode[]).map((m) => (
              <option key={m} value={m}>
                {MODE_META[m].label}
              </option>
            ))}
          </select>
          <ModeIcon className="w-3 h-3 absolute left-1.5 top-1.5 text-slate-500 pointer-events-none" />
        </div>
      </div>
      )}
      {enginesError && <div className="text-[10.5px] text-rose-600">AI 서버 연결 실패: {enginesError}</div>}
    </div>
  );
};

// --- 스레드 -----------------------------------------------------------------------

const UserBubble: React.FC<{ item: Extract<ComposerItem, { kind: "user" }> }> = ({ item }) => {
  const [expanded, setExpanded] = React.useState(false);
  const contexts = item.contexts;
  const COLLAPSE_THRESHOLD = 5; // 5개 초과 시 접기 적용
  const VISIBLE_COUNT = 4; // 접혀있을 때 상위 노출 개수 (3~5개 중 4개)

  const shouldCollapse = contexts.length > COLLAPSE_THRESHOLD;
  const visibleContexts = shouldCollapse && !expanded ? contexts.slice(0, VISIBLE_COUNT) : contexts;
  const hiddenCount = contexts.length - VISIBLE_COUNT;

  return (
    <div className="flex justify-end">
      <div className="max-w-[88%] rounded-2xl rounded-br-md bg-[#f4f4f5] border border-[#e4e4e7] text-[#18181b] px-3 py-2 text-[13px] leading-[1.6] whitespace-pre-wrap break-words">
        {contexts.length > 0 && (
          <div className="flex flex-wrap items-center gap-1 mb-1.5">
            {visibleContexts.map((c) => {
              const imgSrc =
                c.kind === "image"
                  ? (c.media?.previewUrl ?? (c.media?.dataBase64 ? `data:${c.media.mimeType || "image/png"};base64,${c.media.dataBase64}` : undefined))
                  : undefined;
              return (
                <span
                  key={`${c.kind}:${c.id}`}
                  title={c.hint ?? c.label}
                  className={`inline-flex items-center gap-1 px-1.5 py-px rounded text-[10.5px] bg-white border text-[#52525b] ${c.handle && c.role === "target" ? "border-amber-400 ring-1 ring-amber-200/70" : "border-[#e4e4e7]"}`}
                >
                  {imgSrc && <img src={imgSrc} alt={c.label} className="w-4 h-4 rounded-sm object-cover shrink-0 border border-[#e4e4e7]" />}
                  <span>{c.handle ? `${c.handle} ${c.label}` : `@${c.label}`}</span>
                  {c.handle && <span className="opacity-70">{c.role === "target" ? "대상" : "참조"}</span>}
                </span>
              );
            })}
            {shouldCollapse && (
              <button
                type="button"
                onClick={() => setExpanded((prev) => !prev)}
                className="inline-flex items-center gap-0.5 px-1.5 py-px rounded text-[10.5px] font-medium bg-white border border-[#e4e4e7] hover:bg-[#e4e4e7]/60 text-[#52525b] transition-colors cursor-pointer select-none"
              >
                {expanded ? "접기 ▴" : `+외 ${hiddenCount}개 ▾`}
              </button>
            )}
          </div>
        )}
        {item.text}
      </div>
    </div>
  );
};

const ThreadItem: React.FC<{ item: ComposerItem; onApprove(callId: string): void; onDeny(callId: string): void }> = ({
  item,
  onApprove,
  onDeny,
}) => {
  switch (item.kind) {
    case "user":
      return <UserBubble item={item} />;
    case "assistant":
      if (!item.streaming && !item.text.trim()) return null; // 도구 호출 앞뒤의 줄바꿈 조각
      return (
        <div className="flex gap-2">
          <Bot className="w-4 h-4 mt-0.5 text-[#71717a] shrink-0" />
          <div className="min-w-0 flex-1 text-[#18181b] leading-[1.65]">
            <MarkdownText text={item.text} />
            {item.streaming && <span className="inline-block w-1.5 h-3.5 bg-[#71717a] animate-pulse align-middle ml-0.5" />}
          </div>
        </div>
      );
    case "thinking": {
      const durText = item.durationSeconds ? `${item.durationSeconds}초` : undefined;
      const title = durText ? `생각 (${durText})` : "생각 중…";
      return <Collapsible title={title} body={item.text} defaultOpen={item.collapsed === false} />;
    }
    case "agent_tool": {
      const label = agentToolLabel(item.name, item.params);
      const Icon = label.icon === "read" ? FileText : label.icon === "find" ? Search : Terminal;
      const locPath = item.locations?.[0]?.path;
      const failed = item.state === "error";
      return (
        <div className="ml-6 min-w-0" title={label.title}>
          <div className={`flex items-center gap-1.5 text-[11px] min-w-0 ${failed ? "text-rose-600" : "text-slate-500"}`}>
            {failed ? <XCircle className="w-3 h-3 shrink-0" /> : <Icon className="w-3 h-3 shrink-0" />}
            <span className="font-mono shrink-0">{label.name}</span>
            {label.detail && <span className={`truncate ${failed ? "text-rose-500" : "text-slate-600"}`}>{label.detail}</span>}
            {locPath && !label.detail && (
              <span className="text-slate-500 font-mono text-[10px] truncate" title={locPath}>
                {locPath.split(/[\\/]/).pop()}
              </span>
            )}
            {item.state === "running" ? (
              <Loader2 className="w-3 h-3 animate-spin shrink-0" />
            ) : failed ? (
              <span className="shrink-0 rounded px-1 bg-rose-50 border border-rose-200 text-[10px]">실패</span>
            ) : (
              item.output && <span className="text-slate-400 truncate shrink-[2]">{item.output}</span>
            )}
          </div>
          {failed && item.error && (
            <div className="mt-0.5 ml-[18px] text-[10.5px] text-rose-500/90 leading-snug line-clamp-2" title={item.error}>
              {item.error}
            </div>
          )}
        </div>
      );
    }
    case "tool_call":
      return <ToolCallCard item={item} onApprove={onApprove} onDeny={onDeny} />;
    case "notice":
      return (
        <div
          className={`text-[11.5px] rounded-lg px-2.5 py-1.5 border ${
            item.level === "error"
              ? "bg-rose-50 border-rose-200 text-rose-700"
              : item.level === "warning"
                ? "bg-amber-50 border-amber-200 text-amber-800"
                : "bg-slate-50 border-slate-200 text-slate-500"
          }`}
        >
          {item.text}
        </div>
      );
    case "turn_meta":
      return (
        <div className="ml-6 text-[10px] text-slate-400 font-mono tabular-nums">
          {item.model}
          {item.firstTokenMs != null && ` · 첫 토큰 ${(item.firstTokenMs / 1000).toFixed(1)}s`}
          {item.durationMs != null && ` · ${(item.durationMs / 1000).toFixed(1)}s`}
          {item.usage?.input_tokens != null && ` · in ${item.usage.input_tokens} / out ${item.usage.output_tokens ?? 0}`}
        </div>
      );
    default:
      return null;
  }
};

const RISK_STYLE: Record<string, string> = {
  read: "bg-[#f4f4f5] text-[#52525b] border-[#e4e4e7]",
  ui: "bg-[#f4f4f5] text-[#52525b] border-[#e4e4e7]",
  stage: "bg-[#f4f4f5] text-[#18181b] border-[#d4d4d8]",
  write: "bg-[#f4f4f5] text-[#18181b] border-[#d4d4d8]",
  unknown: "bg-[#f4f4f5] text-[#71717a] border-[#e4e4e7]",
};

const ToolCallCard: React.FC<{
  item: Extract<ComposerItem, { kind: "tool_call" }>;
  onApprove(callId: string): void;
  onDeny(callId: string): void;
}> = ({ item, onApprove, onDeny }) => {
  const [open, setOpen] = React.useState(false);
  const StatusIcon =
    item.status === "done"
      ? CheckCircle2
      : item.status === "error" || item.status === "denied"
        ? XCircle
        : item.status === "awaiting_approval"
          ? ShieldAlert
          : Loader2;
  const statusColor =
    item.status === "done"
      ? "text-[#71717a]"
      : item.status === "error" || item.status === "denied"
        ? "text-[#dc2626]"
        : item.status === "awaiting_approval"
          ? "text-[#18181b]"
          : "text-[#a1a1aa] animate-spin";
  return (
    <div
      data-testid="composer-tool-card"
      className={`ml-6 rounded-xl border bg-[#fafafa] text-[11.5px] overflow-hidden ${
        item.status === "awaiting_approval" ? "border-[#18181b] shadow-sm" : "border-[#e4e4e7]"
      }`}
    >
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="w-full flex items-center gap-1.5 px-2.5 py-1.5 text-left cursor-pointer hover:bg-[#f4f4f5]"
      >
        <StatusIcon className={`w-3.5 h-3.5 shrink-0 ${statusColor}`} />
        <span className="font-mono text-[11px] text-[#18181b] shrink-0">{item.name}</span>
        <span className="truncate text-[#71717a]">
          {item.status === "drafting"
            ? `작성 중… ${item.chars ?? 0}자`
            : item.summary !== item.name
              ? item.summary
              : ""}
        </span>
        {item.server && (
          <span className="shrink-0 px-1 py-px rounded bg-[#f4f4f5] text-[#52525b] border border-[#e4e4e7] text-[9.5px] font-medium" title="서버가 실행한 도구 (지식 덱 탐색) — 브라우저 왕복 없이 같은 답변 안에서 이어진다">
            서버
          </span>
        )}
        {item.async && item.status !== "drafting" && (
          <span className="shrink-0 px-1 py-px rounded bg-[#f4f4f5] text-[#52525b] border border-[#e4e4e7] text-[9.5px] font-medium" title="결과를 기다리지 않고 답변 중에 바로 실행됨">
            즉시
          </span>
        )}
        <span className={`ml-auto shrink-0 px-1.5 py-px rounded border text-[9.5px] font-semibold uppercase ${RISK_STYLE[item.risk]}`}>{item.risk}</span>
        {open ? <ChevronDown className="w-3 h-3 text-[#a1a1aa]" /> : <ChevronRight className="w-3 h-3 text-[#a1a1aa]" />}
      </button>
      <ToolTargets args={item.arguments} />
      {item.status === "awaiting_approval" && (
        <div className="flex items-center gap-1.5 px-2.5 pb-2">
          <span className="text-[#52525b] text-[11px] mr-auto">이 도구를 실행할까요?</span>
          <button
            type="button"
            data-testid="composer-tool-approve"
            onClick={() => onApprove(item.callId)}
            className="px-2.5 py-0.5 rounded-md bg-[#18181b] hover:bg-[#27272a] text-white text-[11px] font-medium cursor-pointer"
          >
            허용
          </button>
          <button
            type="button"
            onClick={() => onDeny(item.callId)}
            className="px-2 py-0.5 rounded-md bg-[#f4f4f5] hover:bg-[#e4e4e7] text-[#52525b] text-[11px] cursor-pointer"
          >
            거부
          </button>
        </div>
      )}
      {open && (
        <div className="border-t border-[#e4e4e7] px-2.5 py-2 space-y-1.5 bg-white">
          {item.name === "resource.cite" && Array.isArray(item.arguments?.citations) ? (
            <div className="space-y-1.5">
              {(item.arguments.citations as Array<{ label?: string; lines?: [number, number]; snippet?: string }>).map((c, idx) => (
                <div key={idx} className="p-1.5 rounded bg-[#fafafa] border border-[#e4e4e7] text-[11px]">
                  <div className="font-semibold text-[#18181b] flex items-center justify-between">
                    <span>{c.label || "원천 근거"}</span>
                    {c.lines && <span className="font-mono text-[10px] text-[#52525b] bg-[#f4f4f5] px-1 py-0.5 rounded">L{c.lines[0]}-{c.lines[1]}</span>}
                  </div>
                  {c.snippet && <div className="text-[#52525b] mt-0.5 text-[10.5px] leading-relaxed italic">"{c.snippet}"</div>}
                </div>
              ))}
            </div>
          ) : (
            <>
              <JsonBlock label="arguments" value={item.arguments} />
              {item.output !== undefined && <JsonBlock label="result" value={item.output} />}
            </>
          )}
          {item.error && <div className="text-[#dc2626]">{item.error}</div>}
        </div>
      )}
    </div>
  );
};

/** 도구 인자에 들어 있는 위치(slotId · blockId · pageId · docId · citations)를 칩으로 — 어디가 바뀌는지 바로 눌러 본다. */
const TARGET_KEYS: [string, string][] = [
  ["pageId", "page"],
  ["blockId", "block"],
  ["slotId", "slot"],
  ["docId", "doc"],
  ["chunkId", "backdata"],
];

const ToolTargets: React.FC<{ args: Record<string, unknown> }> = ({ args }) => {
  const targets: { id: string; kind: string; label?: string }[] = [];
  for (const [key, kind] of TARGET_KEYS) {
    const value = args?.[key];
    if (typeof value === "string" && value) targets.push({ id: value, kind });
  }
  const batch = Array.isArray(args?.changes) ? (args.changes as { slotId?: unknown }[]) : [];
  for (const change of batch.slice(0, 12)) {
    if (typeof change?.slotId === "string") targets.push({ id: change.slotId, kind: "slot" });
  }
  const citations = Array.isArray(args?.citations)
    ? (args.citations as Array<{ resourceId?: string; label?: string; lines?: [number, number] }>)
    : [];
  for (const c of citations) {
    if (typeof c?.resourceId === "string" && c.resourceId) {
      const lineHash = Array.isArray(c.lines) && c.lines.length === 2 ? `#L${c.lines[0]}-L${c.lines[1]}` : "";
      const lineLabel = Array.isArray(c.lines) && c.lines.length === 2 ? ` (L${c.lines[0]}-${c.lines[1]})` : "";
      targets.push({
        id: `${c.resourceId}${lineHash}`,
        kind: "resource",
        label: c.label ? `${c.label}${lineLabel}` : undefined,
      });
    }
  }
  if (targets.length === 0) return null;
  return (
    <div className="flex flex-wrap gap-1 px-2.5 pb-1.5 -mt-0.5">
      {targets.map((t, idx) => (
        <EntityChip key={`${t.kind}:${t.id}:${idx}`} id={t.id} kind={t.kind} label={t.label} fallback={null} />
      ))}
      {batch.length > 12 && <span className="text-[10.5px] text-slate-400">외 {batch.length - 12}개</span>}
    </div>
  );
};

const JsonBlock: React.FC<{ label: string; value: unknown }> = ({ label, value }) => (
  <div>
    <div className="text-[9.5px] font-bold uppercase text-slate-400 mb-0.5">{label}</div>
    <pre className="max-h-48 overflow-auto rounded-md bg-white border border-slate-200 p-1.5 text-[10.5px] font-mono text-slate-700 whitespace-pre-wrap break-all">
      {typeof value === "string" ? value : JSON.stringify(value, null, 2)}
    </pre>
  </div>
);

const Collapsible: React.FC<{ title: string; body: string; defaultOpen?: boolean }> = ({ title, body, defaultOpen = false }) => {
  const [open, setOpen] = React.useState(defaultOpen);
  React.useEffect(() => {
    if (defaultOpen !== undefined) setOpen(defaultOpen);
  }, [defaultOpen]);
  return (
    <div className="ml-6 text-[11px] text-slate-500">
      <button type="button" onClick={() => setOpen((o) => !o)} className="inline-flex items-center gap-1 cursor-pointer hover:text-slate-700 font-medium">
        {open ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />} {title}
      </button>
      {open && <div className="mt-1 whitespace-pre-wrap border-l-2 border-slate-200 pl-2 text-slate-600">{body}</div>}
    </div>
  );
};

const EmptyState: React.FC<{ suggestions: ComposerSuggestion[]; onPick(prompt: string): void }> = ({ suggestions, onPick }) => (
  <div className="h-full flex flex-col items-center justify-center text-center px-4 py-6">
    <div className="w-10 h-10 rounded-xl bg-[#f4f4f5] border border-[#e4e4e7] flex items-center justify-center mb-3">
      <Sparkles className="w-5 h-5 text-[#18181b]" />
    </div>
    <div className="text-[13.5px] font-semibold text-[#18181b] mb-1">AI 도우미가 대기 중이에요</div>
    <p className="text-[11.5px] text-[#6b6962] leading-relaxed mb-4 max-w-[270px]">
      원본을 바로 덮어쓰지 않고 제안만 올려 드립니다. 아래 순서대로 시작해 보세요.
    </p>

    {/* 3단계 시작 안내 카드 (작업기억 부하 최소화) */}
    <div className="w-full mb-4 rounded-xl border border-[#e4e4e7] bg-[#fafafa] p-2.5 text-left space-y-1.5 text-[11px]">
      <div className="flex items-start gap-2">
        <span className="w-4 h-4 rounded-full bg-[#18181b] text-white text-[9.5px] font-semibold flex items-center justify-center shrink-0 mt-0.5">1</span>
        <div>
          <span className="font-semibold text-[#18181b]">자료 넣기</span>
          <span className="text-[#6b6962]"> — 우측 [자료] 탭에 내 기획안·팩트 자료를 넣으세요</span>
        </div>
      </div>
      <div className="flex items-start gap-2">
        <span className="w-4 h-4 rounded-full bg-[#18181b] text-white text-[9.5px] font-semibold flex items-center justify-center shrink-0 mt-0.5">2</span>
        <div>
          <span className="font-semibold text-[#18181b]">레퍼런스 고르기</span>
          <span className="text-[#6b6962]"> — 좌측 [레퍼런스] 탭에서 닮고 싶은 문서를 체크하세요</span>
        </div>
      </div>
      <div className="flex items-start gap-2">
        <span className="w-4 h-4 rounded-full bg-[#18181b] text-white text-[9.5px] font-semibold flex items-center justify-center shrink-0 mt-0.5">3</span>
        <div>
          <span className="font-semibold text-[#18181b]">한 줄 지시하기</span>
          <span className="text-[#6b6962]"> — 아래 입력창에 원하는 방향을 말하면 초안을 만들어 드려요</span>
        </div>
      </div>
    </div>

    <div className="w-full space-y-1.5">
      {suggestions.map((s) => (
        <button
          type="button"
          key={s.label}
          data-testid="composer-suggestion"
          onClick={() => onPick(s.prompt)}
          className="w-full text-left px-3 py-2 rounded-lg border border-[#e4e4e7] bg-white hover:bg-[#f4f4f5] text-[11.5px] text-[#18181b] cursor-pointer transition"
        >
          {s.label}
        </button>
      ))}
    </div>
  </div>
);

/** agy 내장 도구 카드 한 줄: read_file 은 파일 이름 · 줄 범위, vibefs MCP 는 도구 이름 · 핵심 인자. */
function agentToolLabel(
  name: string,
  params: Record<string, unknown>
): { name: string; detail: string; title: string; icon: "read" | "find" | "other" } {
  const str = (v: unknown) => (typeof v === "string" ? v : v == null ? "" : JSON.stringify(v));
  if (name === "read_file") {
    const path = str(params.Path);
    const file = path.split(/[\\/]/).pop() || path;
    const s = params.StartLine as number | undefined;
    const e = params.EndLine as number | undefined;
    const range = s || e ? ` L${s ?? 1}–${e ?? (s ?? 1) + 799}` : " L1–800";
    return { name: "read_file", detail: `${file}${range}`, title: path, icon: "read" };
  }
  if (name === "call_mcp_tool") {
    const tool = str(params.ToolName) || "mcp";
    const args = (params.Arguments ?? {}) as Record<string, unknown>;
    const key = args.pattern ?? args.path ?? args.field ?? args.a ?? args.folder ?? args.query ?? "";
    const value = str(args.value);
    return {
      name: tool,
      detail: [str(key), value].filter(Boolean).join(" = "),
      title: `${str(params.ServerName)} · ${tool} ${JSON.stringify(args)}`,
      icon: "find",
    };
  }
  if (name === "invoke_subagent") {
    const prompt = str(params.Prompt);
    return { name: "subagent", detail: prompt.slice(0, 80), title: prompt, icon: "other" };
  }
  // ACP 모드의 MCP 도구는 `mcp_<서버>_<도구>` 이름에 인자가 그대로 온다 (예: mcp_vibefs_ws_glob {pattern})
  const mcp = /^mcp_([^_]+)_(.+)$/.exec(name);
  if (mcp) {
    const [, server, tool] = mcp;
    const { toolSummary: _summary, ...args } = params as Record<string, unknown>;
    const key = args.pattern ?? args.query ?? args.path ?? args.field ?? args.a ?? args.folder ?? "";
    const value = str(args.value);
    return {
      name: tool,
      detail: [str(key), value].filter(Boolean).join(" = "),
      title: `${server} · ${tool} ${JSON.stringify(args)}`,
      icon: "find",
    };
  }
  return { name, detail: "", title: JSON.stringify(params), icon: "other" };
}

export { ContextChip };
