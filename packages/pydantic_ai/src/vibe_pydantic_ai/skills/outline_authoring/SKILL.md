---
name: outline-authoring
description: .outline JSON 트리 문서의 압축 탐색(ol_map/ol_read), Staged 불릿 편집(ol_propose_patch), 통일 근거 인용(<<resource:...>>) 및 이미지 네이티브 첨부 절차.
---

# Outline Authoring Skill

1. **압축 탐색 우선**: `.outline` 원본 JSON을 `read_file`로 통째 덤프하지 말고 항상 `ol_map` → `ol_read`로 필요한 서브트리와 `baseHash`만 조회한다.
2. **기존 문서 · 선택 범위 우선**: `outlineScope`가 활성 상태이거나 기존 마스터 `.outline`이 열려 있으면 `ol_create`로 새 파일을 만들지 않고 `ol_propose_patch`로 Staged 변경안을 제출한다.
3. **1불릿 1줄 및 연산 규율**:
   - 모든 불릿 `text`는 줄바꿈(`\n`) 없는 한 줄로 작성한다.
   - `replace`는 단일 노드 텍스트만 바꾼다 (하위 추가는 `insert_after(inside=true, items=[...])`).
   - 자식이 있는 노드 삭제 시 `recursively=true`를 명시한다.
4. **근거 및 이미지 단일 정본**:
   - 문서·PDF·웹 스크랩 근거: `<<resource: 대상경로 [#앵커] | 실제 원문 발췌>>` 하위 불릿으로 기입한다.
   - 일반 이미지(`.png/.jpg/.webp` 등): 텍스트 태그 대신 `set_file` / `ol_attach_resource(mode="file")` 네이티브 첨부를 사용한다 (`#bbox(...)` 영역 인용일 때만 예외).
   - 기존 `<<resource:...>>` 태그를 지우거나 일반 위키링크로 덮어쓰지 않는다.
5. **열람 후 인용**: 세션에서 실제로 열람된 원천만 인용한다 (이전 `resource-agent` 단계에서 읽은 파일은 세션 `readPaths`에 자동 공유됨).
