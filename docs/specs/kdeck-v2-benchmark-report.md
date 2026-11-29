# kdeck/2 Knowledge Deck Hierarchy Harness — Benchmark & Verification Report

- **Branch:** `feat/kdeck-v2-hierarchy-harness`
- **Base commit:** `1e78275 add-resource-manager`
- **Schema / Rules:** `kdeck/2`, `cards/4`

## 1. Milestone Summary (M1 ~ M4)

| Milestone | Commit | Scope |
|---|---|---|
| **M1** | `c0dd6f0` | Canonical Hierarchy Compiler (`L0~L5`, Stage 0~4), spatial `bbox` ingest, fast ruling-grid table extraction, PDF figure cropping, `PipelineTracer` (`trace.jsonl`, `metrics.json`) |
| **M2** | `0bc0900` | `pipeline_96` whole-document synthesis (`# 이 자료는`, `# 가로축`, `# 밖으로`, `# ⚠️ 결손·상충`, `# 어디로 갈지`), multimodal figure vision enrichment (`visualSummary`), PyMuPDF `clip` `bboxGrounding` gate |
| **M3** | `42e10f4` | `knowledge.synthesis` · `knowledge.locate` · `knowledge.filter_blocks` reader tools & `SKILL.md`, persistent `.vibe/resource-marks.json` + `.vibe/marks.jsonl` Reading Lens store, `/api/vaults/{vault_id}/marks(/verify)` PyMuPDF clip & headless PNG overlay verifier |
| **M4** | `3a4506c` | Recursive SSE `create` propagation on atomic folder swaps (`build.building → build`), Playground v2 `structural` vs `enriched` depth selector & stage labels, named Reading Lens switcher (`replace_set`, Prev/Next jump) & server sync |

---

## 2. Real-Document Corpus Benchmark (Structural Build + Trace Audit)

| Corpus Document | Pages / Kind | Build Time | Nodes (`L0~L4`) | Spatial Blocks (`L5`) | Tables / Cropped Figs | `hierarchyCoverage` | `spatialBbox` | `bboxGrounding` (PyMuPDF `clip`) | All Gates |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| **486p 무목차 가이드 PDF** (`2.공공SW사업-제안요청서-작성을-위한-요구사항-가이드-20210219.pdf`) | 486p PDF (`embedded_toc=0`, `offset=+8`) | **10.18s** (단독) | 715 (`Part I~III`, `Ch.1~17`, `부록 1~2` 100%) | 1,739 (`KEYPOINT 82`, `유의사항 19`, `사례 53`) | 619 / 77 | **1.00** | **0.96** | **1.00** | **11/11 PASS** |
| **69p 실무 RFP PDF** (`제안요청서_통합AX포탈사이트구축_수정본_1P.pdf`) | 69p PDF (`offset=+3`, 56 TOC items) | **1.34s** (단독) | 152 (`Ⅰ~Ⅵ` 100%) | 198 | 68 / 9 | **1.00** | **0.94** | **1.00** | **11/11 PASS** |
| **NIPA 웹 클립** (`NIPA SW사업 단계별 발주 가이드.vclip`) | Web `.vclip` (2 files) | **0.04s** | 5 | 30 | 0 / 7 (UI 아이콘 11종 제거) | N/A | N/A | N/A | **7/7 PASS** |

### Trace-Driven Optimization Log
1. **PyMuPDF table & image bottleneck:** Replaced slow `page.find_tables()` (35s on 69p, >300s on 486p) with native ruling-grid `_extract_tables_fast()` + `TEXTFLAGS_DICT & ~TEXT_PRESERVE_IMAGES` + `get_image_info(xrefs=True)` → **43× faster on 69p (51s → 1.19s), >20× faster on 486p (>300s → 10.18s)**.
2. **Stage 0 Part-specific running headers:** Added extreme-margin (`y0 < 58` / `y1 > 942`) small-font template rule (`>= 3` repeats), stripping `PartⅠ/Ⅱ/Ⅲ` odd-page running headers completely.
3. **Stage 1 visual-row TOC merging & contiguous page guard:** Merged visually co-planar TOC cells (`Chapter N` + title + printed page) and stopped scanning after contiguous TOC pages, fixing `guide_486p` `Part I~III / Ch.1~17 / 부록 1~2` anchoring to 100% (`levelJumps` on `rfp_69p` dropped `124 → 1`).
4. **Stage 2 sidebar callout table guard:** Excluded table-interior cells from left-column sidebar callout detection (eliminating 101 false-positive table callouts on `rfp_69p`) while isolating `KEYPOINT`, `ADVICE`, `sidebar_question`, `warning:유의사항`, and `example:사례` cleanly on `guide_486p`.

---

## 3. End-to-End Real-Document Simulations & Headless Visual Audit

### Simulation 1 — Pointing on `guide_486p` p.34 (`"이게 도대체 무슨 말이야?"`)
- **Tool call:** `knowledge.locate(deckId="guide_486p", page=34, bbox=[250, 120, 620, 880])`
- **Resolved Hierarchy Path:** `Part Ⅱ 소프트웨어 요구사항 상세화 > Chapter 2 기능 요구사항(SFR) > 3. 요구사항 상세화 작성 시 유의사항`
- **Matched L5 Blocks (4/4):**
  - `B-01-00147` (`example:사례`, `bbox=[268, 307, 598, 864]`) `<SW개발비 간이법 산정 표준양식 사례>` + 예외 조항
  - `B-01-00152` (`figure`, `bbox=[328, 348, 508, 564]`, cropped `figures/F-05-05-1.png`) `기능점수 산정 양식`
  - `B-01-00153` (`figure`, `bbox=[337, 602, 499, 819]`, cropped `figures/F-05-05-2.png`) `SW개발비 사업대가 산정 양식`
  - `B-01-00150` (`callout:KEYPOINT`, `bbox=[306, 140, 397, 282]`) `KEYPOINT: 기능점수에 보정계수 적용 후 FP 단가, 이윤, 경비를 반영 하여 사업 대가 산정`
- **Automatic `# 밖으로` Cross-Links on `C-05-05`:** `C-03-05 (p.18, 보정계수/요구사항 분류)`, `C-06-01/02 (p.41-42, 성능 요구사항)`, `C-80-01 (p.467, 부록 1. 기능점수 전환 사례)` + axis `기능점수 · 사업대가 산정`.
- **PyMuPDF `verify_pdf_marks` Result:** `match=4, partial=0, misaligned=0` (**`matchRate = 1.00`**), visually verified on rendered overlay PNG (`p0034.png`) and cropped Excel figure (`F-05-05-2.png`).

### Simulation 2 — Cross-Deck Personalized Reading Lens (`guide_486p` × `rfp_69p`)
- **Tool calls:** `knowledge.synthesis(scope=["guide_486p", "rfp_69p"])` → `knowledge.toc` → `knowledge.filter_blocks(roles=["chapter_cover", "callout:KEYPOINT", "warning"])`
- **Automatic Defect / Trap Detection on `rfp_69p`:**
  - `code_asymmetry (high)`: Detected that `SFR` code is absent while `ECR` (18 occurrences) mixes functional/UI/LLM/data items → automatically included **`Chapter 2 기능 요구사항(SFR)`** alongside `ECR / SER / COR`.
- **Persistent Reading Lens:** Saved `markSetId="lens:부산대-AX포털-필독"` (**30 marks**) into `.vibe/resource-marks.json` alongside `explain:p34` (4 marks) without overwriting.
- **PyMuPDF `verify_pdf_marks` Result:** `match=30, partial=0, misaligned=0` (**`matchRate = 1.00`**), visually verified on rendered overlay PNG (`p0027.png` `KEYPOINT` box exact alignment).

---

## 4. Test Suite Verification

| Suite | Result |
|---|---|
| Backend Pytest (`test_kdeck_v2_hierarchy.py`, `test_kdeck_v2_synthesis.py`, `test_kdeck_v2_reader_and_marks.py`, `test_knowledge.py`, `test_vault_decks.py`, `test_vault_api.py`, `test_vault_watch_events.py`) | **36 passed, 0 failed** |
| `@vibe/ai-vault` (`ai-vault.test.ts`, `knowledge-decks.test.ts`) | **9 passed, 0 failed** |
| `@vibe/playground` (`v2-unified-resource.test.ts` — parser, co-reading marks, Reading Lenses) | **3/3 logic tests passed** (1 fixture test skipped/ENOENT in worktree due to gitignored local `07. 리소스_통합_테스트` folder) |
| TypeScript (`tsc --noEmit` across all modified files) | **0 errors** |
