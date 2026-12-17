---
name: resource-investigation
description: 마운트된 볼트 자료·PDF의 하향식 탐색(ws_overview/ws_collect/ws_grep/ws_read_pdf), 전수 열람 커버리지 준수, 시점·대상 대조 및 비파괴 화면 마킹(res_mark_upsert) 절차.
---

# Resource Investigation Skill

1. **하향식 탐색**: `ws_overview` → `ws_collect`/`ws_grep` → `read_file`/`ws_read_pdf` 순서로 원문을 직접 확인한다.
2. **후보와 근거 구분**: `ws_collect`, `ws_grep`, `ws_plan` 결과는 후보 탐색일 뿐 근거가 아니다. 반드시 `read_file` 또는 `ws_read_pdf`로 읽은 내용만 사실로 채택한다.
3. **전수 확인 규율**: 묶음 전체 분석 요청 시 본 대상(primary) 고유 파일을 모두 읽는다. 초안(draft)과 서식(scaffold)은 확정본에 섞지 않으며, 못 읽은 파일이 있으면 `"읽은 N / 전체 M"`을 명시한다.
4. **시각 마킹**: PDF/이미지 검토·리스크 점검 시 `ws_read_pdf(with_boxes=true)`로 `0..1000` 정규화 `bbox`를 얻은 뒤 `res_mark_upsert`로 비파괴 오버레이 마킹을 생성한다.
5. **표준 근거 출력**: 모든 사실 근거는 `<<resource: 대상경로 [#pN | #L시작-L끝 | #bbox(y1,x1,y2,x2)] | 실제 원문 발췌>>` 형식으로 보고한다.
