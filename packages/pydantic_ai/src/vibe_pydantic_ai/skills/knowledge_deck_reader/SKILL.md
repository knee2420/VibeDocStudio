---
name: knowledge_deck_reader
description: 지식 덱(<context kind="deck">)이 첨부된 경우 표준 계층(L0~L5)·가로축·결손/상충 경고·공간 좌표(bbox)를 활용해 자료 전체를 분석하고 맞춤형 읽기 렌즈를 생성하는 절차.
---

# Knowledge Deck Deep Reader Skill (kdeck/2)

1. 전체 파악·다중 덱 교차 조인은 `knowledge.synthesis` + `knowledge.toc`로 시작한다.
2. PDF 포인팅 질의는 `knowledge.locate(page, bbox)`로 계층·L5 블록·소속 카드·교차 링크를 즉시 역매핑한다.
3. 맞춤형 읽기 렌즈 생성 시 `knowledge.filter_blocks(nodeIds, roles=["chapter_cover", "callout:KEYPOINT", "warning"])`로 좌표를 일괄 추출한 뒤 `res_mark_upsert(markSetId="lens:...", mode="replace_set")`로 저장한다.
4. 정확한 수치·문구 인용 직전에는 `knowledge.source(cardId)`로 원문을 확인한다.
5. 덱에 없는 내용은 추측하지 않고 `"덱에서 찾지 못했다"`로 명시한다.
