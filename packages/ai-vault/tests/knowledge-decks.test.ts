import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  createKnowledgeDeckApi,
  createKnowledgeDeckController,
  decksForSource,
  deckOfFolder,
  formatDeckStage,
  isKdeckPath,
  knowledgeDeckContextProvider,
  knowledgeDeckSkillAction,
  pickSkillDecks,
  type KnowledgeDeckApi,
  type VaultDeckView,
} from "../src/index";

function deck(over: Partial<VaultDeckView> & { id: string; sources: string[] }): VaultDeckView {
  const { sources, ...rest } = over;
  return {
    title: over.id,
    vaultDir: `${sources[0].replace(/\.[^.]+$/, "")}.kdeck`,
    sourceVaultPaths: sources,
    sources: sources.map((path) => ({ path, exists: true, changed: false })),
    status: "ready",
    progress: 100,
    depth: "structural",
    isChecked: true,
    usable: true,
    stale: false,
    missingSource: false,
    ...rest,
  };
}

const RFP = deck({ id: "d-rfp", sources: ["입찰/RFP.pdf"] });
const GUIDE = deck({ id: "d-guide", sources: ["가이드/요구사항가이드.pdf"] });
const OFF = deck({ id: "d-off", sources: ["입찰/과업지시서.pdf"], isChecked: false });
const FOLDER = deck({ id: "d-folder", sources: ["자료모음"], vaultDir: "자료모음/자료모음.kdeck" });

describe("knowledge decks — 원본 ↔ 덱 연결", () => {
  it("원본 파일 · 폴더 안의 파일에서 덱을 찾는다", () => {
    assert.deepEqual(decksForSource([RFP, GUIDE], "입찰/RFP.pdf").map((d) => d.id), ["d-rfp"]);
    assert.deepEqual(decksForSource([FOLDER], "자료모음/sub/a.pdf").map((d) => d.id), ["d-folder"]);
    assert.equal(decksForSource([RFP], "입찰/다른.pdf").length, 0);
    assert.equal(deckOfFolder([RFP], "입찰/RFP.kdeck")?.id, "d-rfp");
    assert.ok(isKdeckPath("입찰/RFP.kdeck/build/cards/C-01.md"));
    assert.ok(!isKdeckPath("입찰/RFP.pdf"));
  });
});

describe("knowledge decks — 스킬은 요청할 때만", () => {
  it("보는 자료와 이어진 ON 덱만 고르고, 없으면 ON 덱 전부", () => {
    const all = [RFP, GUIDE, OFF];
    assert.deepEqual(pickSkillDecks(all, ["입찰/RFP.pdf"]).decks.map((d) => d.id), ["d-rfp"]);
    // OFF 덱은 보고 있어도 쓰지 않는다
    const off = pickSkillDecks(all, ["입찰/과업지시서.pdf"]);
    assert.equal(off.matched, false);
    assert.deepEqual(off.decks.map((d) => d.id), ["d-rfp", "d-guide"]);
    // 폴더를 고르면 그 안의 원본 덱
    assert.deepEqual(pickSkillDecks(all, ["가이드"]).decks.map((d) => d.id), ["d-guide"]);
    // 칩에서 뺀 덱 제외 · 색인 안 된 덱 제외
    assert.deepEqual(pickSkillDecks(all, ["입찰/RFP.pdf"], ["d-rfp"]).decks.map((d) => d.id), ["d-guide"]);
    assert.equal(pickSkillDecks([{ ...RFP, usable: false }], ["입찰/RFP.pdf"]).decks.length, 0);
  });

  it("스킬이 꺼져 있으면 덱을 첨부하지 않고, /지식덱 으로 켜면 관련 덱만 kind=deck 으로 붙는다", async () => {
    const api: KnowledgeDeckApi = {
      scan: async () => [RFP, GUIDE, OFF],
      promote: async () => RFP,
      setEnabled: async (id, enabled) => ({ ...[RFP, GUIDE, OFF].find((d) => d.id === id)!, isChecked: enabled }),
      reindex: async () => RFP,
      remove: async () => undefined,
    };
    const ctl = createKnowledgeDeckController({ api });
    await ctl.refresh();
    const provider = knowledgeDeckContextProvider(ctl, () => ["입찰/RFP.pdf"]);
    assert.deepEqual(provider.current?.(), []);

    const action = knowledgeDeckSkillAction(ctl);
    assert.ok(action.surfaces.includes("composer") && action.run);
    action.run!({});
    const refs = provider.current?.() ?? [];
    assert.deepEqual(refs.map((r) => [r.kind, r.id]), [["deck", "d-rfp"]]);
    assert.match(refs[0].content ?? "", /원본: 입찰\/RFP\.pdf/);

    // 원본 뷰어에서 OFF 로 바꾸면 스킬이 그 덱을 쓰지 않는다
    await ctl.setEnabled("d-rfp", false);
    assert.deepEqual((provider.current?.() ?? []).map((r) => r.id), ["d-guide"]);

    action.run!({});
    assert.deepEqual(provider.current?.(), []);
    ctl.dispose();
  });

  it("색인 중인 덱이 있으면 끝날 때까지 다시 스캔한다", async () => {
    let calls = 0;
    const timers: Array<() => void> = [];
    const api = {
      scan: async () => {
        calls += 1;
        return [calls < 3 ? { ...RFP, status: "indexing", progress: 40, usable: false } : RFP];
      },
    } as unknown as KnowledgeDeckApi;
    const ctl = createKnowledgeDeckController({ api, setTimer: (fn) => timers.push(fn), clearTimer: () => undefined });
    await ctl.refresh();
    while (timers.length) {
      timers.shift()!();
      await new Promise((r) => setTimeout(r, 0));
    }
    assert.equal(calls, 3);
    assert.equal(ctl.store.getState().decks[0].status, "ready");
  });
});

describe("knowledge decks — API 경로", () => {
  it("볼트 덱 엔드포인트를 부른다", async () => {
    const seen: string[] = [];
    const fetchFn = (async (url: string, init?: RequestInit) => {
      seen.push(`${init?.method ?? "GET"} ${url} ${init?.body ?? ""}`);
      const body = url.endsWith("/decks") ? { decks: [RFP] } : url.endsWith("/promote") ? { deck: RFP, job: {} } : RFP;
      return new Response(JSON.stringify(body), { status: 200 });
    }) as unknown as typeof fetch;
    const api = createKnowledgeDeckApi({ apiBaseUrl: "http://x", vaultId: "v 1", fetchFn });
    await api.scan();
    await api.promote(["입찰/RFP.pdf"]);
    await api.setEnabled("d-rfp", false);
    await api.cancelJob?.("job_123");
    assert.equal(seen[0], "GET http://x/api/knowledge/vault/v%201/decks ");
    assert.match(seen[1], /^POST http:\/\/x\/api\/knowledge\/vault\/v%201\/promote .*"sourcePaths":\["입찰\/RFP.pdf"\]/);
    assert.match(seen[2], /^POST .*\/decks\/d-rfp\/enabled \{"enabled":false\}/);
    assert.equal(seen[3], "POST http://x/api/knowledge/jobs/job_123/cancel ");
  });

  it("실시간 진행 단계 문자열과 배치/비전 로그 스트리밍 및 중지 요청이 동작한다", async () => {
    assert.equal(
      formatDeckStage("enrich", { batches: 16, done: 4, cards: 16, segments: 62, elapsedSeconds: 75 }),
      "LLM 보강 · 배치 4/16 · 카드 16/62 · 1m 15s"
    );
    assert.equal(formatDeckStage("vision", { visionDone: 2, visionTotal: 5, elapsedSeconds: 12 }), "그림 비전 · 2/5 · 12s");

    const logs: string[] = [];
    const cancelled: string[] = [];
    let tick = 0;
    const api: KnowledgeDeckApi = {
      scan: async () => {
        tick += 1;
        if (tick === 1) {
          return [{ ...RFP, status: "indexing", progress: 25, stage: "enrich", jobId: "j-1", stageDetail: { batches: 4, done: 1, cards: 4, segments: 16 }, usable: false }];
        }
        if (tick === 2) {
          return [{ ...RFP, status: "indexing", progress: 50, stage: "enrich", jobId: "j-1", stageDetail: { batches: 4, done: 2, cards: 8, segments: 16 }, usable: false }];
        }
        return [{ ...RFP, status: "cancelled", progress: 50, stage: "cancelled", jobId: "j-1", usable: false }];
      },
      promote: async () => RFP,
      setEnabled: async () => RFP,
      reindex: async () => RFP,
      remove: async () => undefined,
      cancelJob: async (jobId) => {
        cancelled.push(jobId);
      },
    };
    const ctl = createKnowledgeDeckController({
      api,
      pushLog: (_level, msg) => logs.push(msg),
      setTimer: () => 0,
      clearTimer: () => undefined,
    });
    await ctl.refresh();
    await ctl.refresh();
    await ctl.cancel("d-rfp");
    assert.deepEqual(cancelled, ["j-1"]);
    assert.ok(logs.some((m) => m.includes("배치 1/4")));
    assert.ok(logs.some((m) => m.includes("배치 2/4")));
    assert.ok(logs.some((m) => m.includes("취소됨")));
    ctl.dispose();
  });
});
