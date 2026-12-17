# `vibe-pydantic-ai` (Spec-Kit · Pydantic AI + `pydantic-graph` + `agy acp`)

API 키 직호출 없이 **100% `agy acp --stdio` 구독** 위에서 Pydantic AI(`AcpModel(Model)`) · `pydantic-graph` v2(`GraphBuilder`) · `FastA2A` 규격으로 멀티 에이전트를 오케스트레이션하는 실험 패키지입니다.

## 실행 방법 (독립 `.venv`)

```powershell
# 1. 서버 기동 (기본 포트 :8102)
& "c:\AI_Projects\WebNovelAssistant\VibeDocStudio\packages\pydantic_ai\.venv\Scripts\python.exe" -m vibe_pydantic_ai.server

# 2. 단위 · 게이트 테스트
& "c:\AI_Projects\WebNovelAssistant\VibeDocStudio\packages\pydantic_ai\.venv\Scripts\pytest.exe" tests\test_harness.py -v

# 3. 라이브 agy ACP 하네스 검증
& "c:\AI_Projects\WebNovelAssistant\VibeDocStudio\packages\pydantic_ai\.venv\Scripts\python.exe" tests\live_acp_eval.py gemini-3.8-flash-low
```

## 주요 엔드포인트 (`http://127.0.0.1:8102`)
* `GET /health` · `GET /.well-known/agent-card.json` · `GET /a2a/{agent_id}/.well-known/agent-card.json`
* `POST /v3/runs` (SSE: `trace` · `effect` · `message` · `done`)
* `POST /v3/proposals/{proposal_id}/decide` · `POST /v3/undo/{batch_id}` · `POST /v3/runs/{run_id}/cancel`
* `POST /v3/vault/ensure-demo` · `GET /v3/vault/tree` · `GET /v3/vault/file` · `GET /v3/test-queries`
