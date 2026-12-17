import assert from "node:assert/strict";
import test from "node:test";

import {
  checkEngineHealth,
  decideProposal,
  ensureDemoVault,
  fetchTestQueries,
  fetchVaultFile,
  fetchVaultTree,
  streamV3Run,
  undoBatch,
  type KernelEffect,
  type V3EngineId,
  type V3RunMessage,
  type V3TraceEvent,
} from "../model/v3KernelClient";

const ENGINES: readonly V3EngineId[] = ["google-adk", "pydantic-ai"];

for (const engine of ENGINES) {
  test(`v3 UI client E2E against live ${engine} ACP server`, async () => {
    const h = await checkEngineHealth(engine);
    assert.equal(h.ok, true, `${engine} /health must be ok: ${h.error}`);
    assert.equal(h.transport, "agy-acp");

    const queries = await fetchTestQueries(engine);
    assert.ok(queries.length >= 8, "should return at least 8 test queries");

    const demo = await ensureDemoVault(engine);
    assert.ok(demo.vaultRoot.length > 0);

    const files = await fetchVaultTree(engine, demo.vaultRoot);
    assert.ok(files.some((f) => f.path.endsWith(".outline")), "demo vault should contain .outline");
    assert.ok(files.some((f) => f.path.endsWith(".pdf")), "demo vault should contain .pdf");

    const outlineBefore = await fetchVaultFile(engine, demo.vaultRoot, demo.defaultOutline);
    assert.equal(outlineBefore.kind, "outline");

    // Live COMBO-01 (resource -> outline sequential A2A + H15 + Staged Proposal) via exact UI SSE client!
    const traces: V3TraceEvent[] = [];
    const effects: KernelEffect[] = [];
    let finalMsg: V3RunMessage | null = null;
    let errMsg: string | null = null;
    const sessionId = `ui_e2e_${engine}_${Date.now()}`;

    await streamV3Run({
      engine,
      sessionId,
      prompt:
        "회의록_1215.md 를 read_file 로 읽고 확정 출시일을 확인한 뒤, 주요 일정.outline 의 PLN-01 하위에 <<resource: 회의록_1215.md #L5-L5 | ...>> 근거 태그와 함께 ol_propose_patch 로 Staged 제안해 줘.",
      vaultRoot: demo.vaultRoot,
      activePath: demo.defaultOutline,
      model: "gemini-3.8-flash-low",
      permissionMode: "auto-stage",
      forceRoute: "resource_to_outline",
      onTrace: (t) => traces.push(t),
      onEffect: (e) => effects.push(e),
      onMessage: (m) => {
        finalMsg = m;
      },
      onError: (e) => {
        errMsg = e;
      },
    });

    assert.equal(errMsg, null, `${engine} SSE error: ${errMsg}`);
    assert.ok(finalMsg, `${engine} must emit final message`);
    const msg = finalMsg as V3RunMessage;
    assert.ok(msg.readPaths.includes("회의록_1215.md"), `${engine} readPaths must contain 회의록_1215.md`);
    const stagedEff = effects.find((e) => e.type === "proposal.staged");
    assert.ok(stagedEff, `${engine} must emit proposal.staged KernelEffect`);

    const proposalId = String(stagedEff.payload.proposalId);
    const applied = await decideProposal(engine, proposalId, sessionId, "approved");
    assert.equal(applied.ok, true, `${engine} proposal apply failed: ${applied.for_llm}`);

    const batchId = String(applied.data?.batchId ?? "");
    assert.ok(batchId.length > 0, "apply must return Undo batchId");

    const undone = await undoBatch(engine, batchId, sessionId);
    assert.equal(undone.ok, true, `${engine} undo failed: ${undone.for_llm}`);
  });
}
