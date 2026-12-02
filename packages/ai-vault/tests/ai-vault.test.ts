import assert from "node:assert/strict";
import { describe, it } from "node:test";

import type { ToolRunContext, WorkspaceTool } from "@vibe/ai-kernel";
import { createVDocUiBridgeStore } from "@vibe/canvas-state";
import { MemoryVaultAdapter } from "@vibe/vault-core";
import { createDefaultVDoc, createVDocStore, serializeVDocJson } from "@vibe/vault-formats";
import { insertBlock, type LayoutBlock, type VDocDocument } from "@vibe/vdoc-schema";

import {
  createV2AiStore,
  createV2ContextProviders,
  createV2Tools,
  resolveSelectedTabPaths,
  resourceMountPayload,
  workbenchPayload,
  type OpenTabsSnapshot,
  type V2AiEnv,
  type V2ToolHost,
} from "../src/index";

const PATH = "a/doc.vdoc";

function setup() {
  let doc: VDocDocument = createDefaultVDoc("Doc", "a4");
  const pageId = doc.pages[0].pageId;
  doc = { ...doc, pages: doc.pages.map((p) => ({ ...p, blocks: [] })) };
  for (const i of [1, 2, 3]) {
    const block = { blockId: `b${i}`, kind: "callout-box", title: `B${i}`, slotId: `s${i}`, tone: "info" } as unknown as LayoutBlock;
    doc = insertBlock(doc, pageId, block, { [`s${i}`]: { slotId: `s${i}`, label: `칸${i}`, role: "editable-slot", content: `<p>${i}</p>`, backDataRefs: [] } }, i - 1);
  }
  const vault = new MemoryVaultAdapter();
  vault.createFolder("a");
  vault.createFile(PATH, serializeVDocJson(doc));
  const bridge = createVDocUiBridgeStore();
  const env: V2AiEnv = {
    vault,
    vaultId: "v",
    vaultRootPath: null,
    vdocUiBridge: bridge,
    store: createV2AiStore("v", null),
    activeDocPath: () => PATH,
    activeTabPath: () => PATH,
    textSelection: () => null,
    explorerSelection: () => [],
    docs: createVDocStore(vault),
  };
  const revealed: string[][] = [];
  const host: V2ToolHost = {
    controller: { getState: () => ({ items: [], sessionId: null }) } as unknown as V2ToolHost["controller"],
    revealSlot: () => undefined,
    revealSelection: (path, items) => {
      bridge.getState().setSelection(path, items);
      revealed.push(items.map((i) => i.id));
    },
    openPath: () => undefined,
    showExplorer: () => undefined,
  };
  return { env, bridge, host, revealed, pageId };
}

const run = async (tools: WorkspaceTool<any>[], name: string, args: unknown) => {
  const tool = tools.find((t) => t.name === name);
  assert.ok(tool, `도구 없음: ${name}`);
  return tool.run(args, { callId: "t" } as ToolRunContext);
};

describe("@vibe/ai-vault — 다중 선택 연계", () => {
  it("캔버스에서 여러 개를 고르면 '현재 선택' 첨부가 slot-range 하나로", () => {
    const { env, bridge } = setup();
    bridge.getState().setSelection(PATH, [
      { id: "b1", kind: "block", blockId: "b1" },
      { id: "s3", kind: "slot", blockId: "b3" },
    ]);
    const sel = createV2ContextProviders(env).find((p) => p.id === "selection");
    const refs = sel?.current?.() ?? [];
    assert.equal(refs.length, 1);
    assert.equal(refs[0].kind, "slot-range");
    assert.deepEqual(refs[0].meta?.unitIds, ["b1", "s3"]);
    assert.deepEqual(refs[0].meta?.slotIds, ["s3"]);
    const wb = workbenchPayload(env) as { selection: string[]; selectionBlocks: string[] };
    assert.deepEqual(wb.selection, ["s3"]);
    assert.deepEqual(wb.selectionBlocks, ["b1"]);
  });

  it("canvas.select: 칸 · 블록 여러 개를 캔버스에 고르고 없는 것은 건너뛴다", async () => {
    const { env, host, bridge, revealed } = setup();
    const tools = createV2Tools(env, host);
    const res = (await run(tools, "canvas.select", { slotIds: ["s1", "nope"], blockIds: ["b2"] })) as { selected: string[]; skipped: { id: string }[] };
    assert.deepEqual(res.selected, ["s1", "b2"]);
    assert.deepEqual(res.skipped.map((s) => s.id), ["nope"]);
    assert.deepEqual(revealed, [["s1", "b2"]]);
    assert.equal(bridge.getState().getForPath(PATH).selection.items.length, 2);
  });

  it("canvas.select: 고를 것이 하나도 없으면 오류", async () => {
    const { env, host } = setup();
    await assert.rejects(() => Promise.resolve(run(createV2Tools(env, host), "canvas.select", { slotIds: ["x"] })));
  });

  it("탐색기에서 여러 파일 고르면 첨부 후보", () => {
    const { env } = setup();
    env.vault.createFile("a/note.md", "# n");
    const e2: V2AiEnv = { ...env, explorerSelection: () => [PATH, "a/note.md"] };
    const refs = createV2ContextProviders(e2).find((p) => p.id === "explorer-selection")?.current?.() ?? [];
    assert.equal(refs.length, 2);
  });
});

describe("@vibe/ai-vault — 열린 탭(Group / 단독 탭) 컨텍스트", () => {
  it("기본은 활성 탭 그룹 자동 추적이며, 그룹 전환 · 수동 토글 · PDF 리소스 마운트까지 연동된다", () => {
    const { env } = setup();
    env.vault.createFolder("docs");
    env.vault.createFile("docs/rfp.pdf", "");
    env.vault.createFile("docs/checklist.md", "# 체크리스트\n- 제출서류");
    env.vault.createFile("a/standalone.md", "# 단독 메모");

    let activeGroup: string | null = "g2";
    let activePath: string | null = "docs/checklist.md";
    const snap = (): OpenTabsSnapshot => ({
      groups: [
        {
          id: "g1",
          title: "Group 1",
          color: "#8a5cf5",
          active: activeGroup === "g1",
          tabs: [{ tabId: "t1", path: PATH, title: "doc.vdoc", viewType: "vibe-vdoc", active: activePath === PATH, tabGroupId: "g1" }],
        },
        {
          id: "g2",
          title: "Group 2",
          color: "#4ea1ff",
          active: activeGroup === "g2",
          tabs: [
            { tabId: "t2", path: "docs/rfp.pdf", title: "rfp.pdf", viewType: "resource-pdf", active: activePath === "docs/rfp.pdf", tabGroupId: "g2" },
            { tabId: "t3", path: "docs/checklist.md", title: "checklist.md", viewType: "raw-code", active: activePath === "docs/checklist.md", tabGroupId: "g2" },
          ],
        },
      ],
      ungrouped: [
        { tabId: "t4", path: "a/standalone.md", title: "standalone.md", viewType: "raw-code", active: activePath === "a/standalone.md" },
      ],
      activeTabPath: activePath,
      activeTabGroupId: activeGroup,
    });

    const e2: V2AiEnv = { ...env, vaultRootPath: "/vault-root", getOpenTabs: snap };

    // 1) active-group 모드: Group 2 가 활성이면 Group 2 의 모든 탭 자동 포함 + PDF 상위 폴더 자동 마운트
    assert.deepEqual(resolveSelectedTabPaths(e2), ["docs/rfp.pdf", "docs/checklist.md"]);
    const provider = createV2ContextProviders(e2).find((p) => p.id === "open-tabs");
    assert.ok(provider?.auto);
    const refs2 = provider?.current?.() ?? [];
    assert.deepEqual(refs2.map((r) => r.id), ["tab:docs/rfp.pdf", "tab:docs/checklist.md"]);
    assert.match(refs2[0].content ?? "", /ws_read_pdf/);
    assert.match(refs2[1].content ?? "", /체크리스트/);
    const mount = resourceMountPayload(e2);
    assert.ok(mount?.roots.some((r) => r.id === "vault:docs"));

    // 2) 활성 그룹이 Group 1 으로 바뀌면 자동 추적
    activeGroup = "g1";
    activePath = PATH;
    assert.deepEqual(resolveSelectedTabPaths(e2), [PATH]);

    // 3) 활성 탭이 단독 탭이면 그 단독 탭 추적
    activeGroup = null;
    activePath = "a/standalone.md";
    assert.deepEqual(resolveSelectedTabPaths(e2), ["a/standalone.md"]);

    // 4) 수동 체크 토글: 현재 추적 중인 탭에서 Group 2 전체를 추가하면 manual 모드로 부드럽게 전환
    const seed = resolveSelectedTabPaths(e2);
    e2.store.getState().toggleTabPaths(["docs/rfp.pdf", "docs/checklist.md"], true, seed);
    assert.equal(e2.store.getState().tabContextMode, "manual");
    assert.deepEqual(resolveSelectedTabPaths(e2), ["a/standalone.md", "docs/rfp.pdf", "docs/checklist.md"]);

    // 5) 끄기 모드: 첨부 0건
    e2.store.getState().setTabContextMode("off");
    assert.deepEqual(resolveSelectedTabPaths(e2), []);
  });
});
