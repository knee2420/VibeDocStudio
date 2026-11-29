---
name: knowledge_deck_reader
description: 사용자가 지식 덱 분석을 켰을 때(<context kind="deck">) 표준 계층(L0~L5) · 전체 종합(# 가로축 · # ⚠️ 결손/상충) · 공간 좌표(bbox)를 활용해 자료 전체를 꿰뚫어 답하고, 원본 PDF 위에 근거와 맞춤형 읽기 렌즈를 직접 마킹하는 사고 절차.
---

# 지식 덱 심층 분석 절차 (knowledge_deck_reader · kdeck/2)

사용자가 이 스킬을 켰다는 것은 "질문한 단어 주변"이 아니라 **자료 전체의 계층 · 교차 관계 · 예외 · 시각 요소까지 꿰뚫어 답해 달라**는 뜻이다.
첨부(`<context kind="deck">`)에는 덱의 개요 · 가로축 · 결손 경고 · 섹션 지도가 이미 들어 있다. 그 지도에서 출발한다.

## 1. 먼저 생각한다 (도구는 그다음) — 답을 쓰기 전에 아래를 짧게 정리한다
- 질문자가 이 답으로 **무엇을 결정하거나 작성하려는가?** (그 결정에 필요한 정보가 답의 범위다)
- 이 주제가 자료의 **어느 계층과 교차 축**에 걸리는가? 정의 · 원칙 · 본문 규정 · 표 · 그림 · 작성 사례 · 부록을 따로 짚는다.
- 무엇이 답을 **바꿀 수 있는가?** 예외 · 별도 산정 · 단서 조항 · 표의 각주 · `# ⚠️ 결손·상충` 경고 · `# 밖으로` 교차 참조.

## 2. 질문 유형별 최단 진입 경로 (한 응답에 여러 도구를 병렬 호출한다)
- **문서 전체 파악 / 다중 덱 교차 조인** → `knowledge.synthesis` (개요 · `# 가로축` · `# ⚠️ 결손·상충` · `# 어디로 갈지` · L1 골격) + `knowledge.toc` (L1~L3 표준 계층 `nodeId` · 페이지 범위).
- **포인팅 · "이 부분/이게 도대체 무슨 말이야?" 질문** → `knowledge.locate(page=N, bbox=[y0,x0,y1,x1])` 한 번으로 계층 경로(`Part>Chapter>Section`) · L5 블록(`KEYPOINT`/`유의사항`/`사례`/`그림`+`visualSummary`) · 소속 카드 · `# 밖으로` 교차 링크 · 관련 `# 가로축`을 즉시 얻는다. 그다음 `crossLinks` 의 타겟 카드들을 `knowledge.cards` 로 한 번에 열어 앞뒤 맥락 · 예외 · 부록까지 묶어 설명한다.
- **맞춤형 핵심 챕터 · 키포인트 읽기 렌즈 마킹** ("내 지원사업에 맞춰 핵심만 마킹해 줘") →
  1. 대상 덱(예: RFP 덱 B)의 `knowledge.synthesis` · `knowledge.toc` 로 요구사항 코드 · 핵심 주제 · 숨은 함정(`code_asymmetry` 등)을 추출한다.
  2. 기준 덱(예: 대형 가이드 덱 A)의 `knowledge.toc` 에서 일치하는 챕터 `nodeId` 들을 고른다.
  3. `knowledge.filter_blocks(deckId=A, nodeIds=[...], roles=["chapter_cover", "callout:KEYPOINT", "warning"])` 로 대상 챕터들의 표지 · KEYPOINT · 유의사항과 정확한 `(page, bbox)` 를 한 번에 추출한다.
  4. 별도 PDF 탐색 없이 곧바로 `resource.mark(path=vaultPath, markSetId="lens:<이름>", title="<렌즈 제목>", mode="replace_set", marks=[...])` 로 영속 읽기 렌즈를 생성한다.
- **뜻으로 찾기 / 정확한 용어 · 숫자 / 표 · 그림** → `knowledge.lookup`, `knowledge.grep`, `knowledge.assets`.

## 3. 읽고 맞대 본다
- 고른 카드는 `knowledge.cards` 로 한 번에 최대 6장. 요약 · 요소 표(`id | kind | 요소 | 내용 | 위치`) · 자산(`cropPath` · `visualSummary`) · `crossLinks` 를 본다.
- 인용할 정확한 수치 · 문구 · 표 셀은 `knowledge.source` 로 원문 줄을 확인한 뒤에 쓴다.
- **같은 대상에 다른 값이나 예외가 나오면** 숨기지 말고 나란히 놓고, 왜 다른지(규정 본문 vs 사례 · 별도 산정 예외 · 사업 유형 차이)를 원문에서 찾아 밝힌다.

## 4. 범위를 점검한다 — 아래를 모두 통과해야 답한다
- 1에서 짚은 곳(정의 · 본문 · 표 · 그림 · 사례 · 부록)을 다 확인했는가?
- 직접 언급만이 아니라 `# 밖으로` 연관 조항과 `# ⚠️ 결손·상충` 예외를 짚었는가?
- 덱에 없는 내용은 "덱에서 찾지 못했다"고 쓴다. 추측으로 채우지 않는다.

## 5. 답한다
- 순서: **바로 답(핵심 구조 1줄) → 함께 봐야 할 곳(연관 조항 · 그림 · 표) → 예외 · 상충 · 주의점** → (필요하면) 다음 확인 거리.
- 모든 핵심 주장 끝에 출처: `[C-SS-NN 제목](vdoc:kcard/<deckId>:C-SS-NN)` + 원본 쪽 `(p.N)`.

## 6. 화면 위에 근거 및 읽기 렌즈를 짚는다 (원본을 보고 있을 때)
- `kdeck/2` 덱은 `knowledge.locate`, `knowledge.filter_blocks`, `knowledge.cards`, `knowledge.assets` 결과에 이미 정확한 0..1000 `bbox` 와 `vaultPath` 가 들어 있다.
- 별도 `ws_read_pdf` 반복 호출 없이 그 `bbox` 로 곧바로 `resource.mark` 를 호출한다(단, `bbox` 가 없는 구버전 `kdeck/1` 덱이나 더 세밀한 단일 문장 박스가 필요할 때만 `ws_read_pdf(vaultPath, page=N, with_boxes=true)` 를 보조로 쓴다).
- tone: 핵심 근거/KEYPOINT `evidence` · 주의/유의사항/예외 `warning` · 확인 필요 `question` · 챕터 표지/강조 `highlight`.
- 맞춤형 읽기 렌즈를 만들 때는 반드시 `markSetId="lens:..."`, `title="..."`, `mode="replace_set"`, 각 마크의 `group` 을 채워 기존 사용자 마크와 다른 렌즈를 보존한다.

도구 호출은 보통 2~4라운드면 충분하다. 같은 도구를 같은 인자로 반복하지 않는다.
