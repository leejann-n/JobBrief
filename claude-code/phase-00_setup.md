# Phase 0 — 프로젝트 셋업

CLAUDE.md, docs/ARCHITECTURE.md를 먼저 읽고, JobBrief 프로젝트의 기본 골격을 만들어줘. 이번 Phase에서는 데이터 수집이나 분석 기능은 만들지 마.

## 할 일

1. **pyproject.toml** (uv 기준)
   - 패키지명 `jobbrief`, src 레이아웃 (`src/jobbrief/`)
   - 의존성: anthropic, langgraph, pydantic, pydantic-settings, httpx, tenacity, chromadb, sentence-transformers, streamlit, pypdf, rapidfuzz, sqlglot, python-dotenv
   - 개발 의존성: pytest, pytest-mock, ruff
   - ruff 설정(line-length 100, isort 포함), pytest 설정(`integration` 마커 등록, 기본 실행에서 제외)
   - 버전은 최신 안정 버전으로 하되 하한만 지정

2. **패키지 구조**: ARCHITECTURE.md 6장의 디렉터리를 모두 만들고 각 패키지에 `__init__.py` 생성. 아직 구현하지 않을 모듈 파일은 만들지 마. 패키지 폴더만.

3. **`src/jobbrief/config.py`**
   - pydantic-settings로 `.env.example`의 모든 키를 읽는 `Settings` 클래스
   - `get_settings()` (lru_cache)
   - 경로 값은 `Path`로, 필요한 디렉터리는 없으면 생성하는 헬퍼

4. **`src/jobbrief/llm/`**
   - `prompt_loader.py`: `load_prompt(path: str, **vars) -> str`
     - `prompts/` 기준 상대 경로
     - `{{var}}` 치환, 누락 변수나 사용되지 않은 변수가 있으면 예외
     - 파일 맨 위의 `---` 프런트매터(name, version, description)는 파싱해서 메타데이터로 반환 가능하게 하고 본문에서는 제거
     - 본문을 `# System`과 `# User` 블록으로 나눠 `Prompt(system, user, meta)`로 반환 (형식은 `prompts/README.md` 참고)
     - JSON 예시의 단일 중괄호 `{ }`는 건드리지 않고 `{{ }}`만 치환
     - 기존 `prompts/` 파일 전부를 로드해 보는 테스트 포함 (형식 오류 조기 발견)
   - `client.py`: `LLMClient` 프로토콜 + `AnthropicClient` 구현
     - `complete(system: str, user: str, **kw) -> str`
     - `complete_json(system, user, schema: type[BaseModel]) -> BaseModel`
       - 응답에서 JSON 추출(코드블록 포함 대응) → Pydantic 검증 → 실패 시 오류 메시지를 덧붙여 1회 재시도 → 그래도 실패하면 `LLMOutputError`
     - 시스템 프롬프트 앞에 `prompts/shared/guardrails.md`를 자동으로 붙임
     - 토큰 사용량을 로그로 남기고 누적 카운터 제공 (평가 단계의 비용 측정용)
   - `fake.py`: 테스트용 `FakeLLMClient` (미리 등록한 응답을 순서대로 또는 키로 반환)

5. **로깅 설정**: `src/jobbrief/logging_setup.py`, LOG_LEVEL 반영

6. **테스트**
   - `tests/test_prompt_loader.py`: 치환, 누락 변수 예외, 프런트매터 제거
   - `tests/test_llm_json.py`: FakeLLM으로 잘못된 JSON → 재시도 → 성공/실패 경로
   - `tests/conftest.py`: 임시 디렉터리 기반 settings 픽스처

7. **data/ 하위 폴더**(raw, processed, user, eval)와 `.gitkeep` 확인

## 완료 조건
- [ ] `uv sync` 성공
- [ ] `uv run pytest -q` 전부 통과
- [ ] `uv run ruff check .` 통과
- [ ] `uv run python -c "from jobbrief.config import get_settings; print(get_settings().llm_model)"` 동작
- [ ] CLAUDE.md 4장의 명령어 목록이 실제와 맞음
- [ ] docs/ROADMAP.md Phase 0 체크

먼저 계획(만들 파일 목록, 주요 설계 결정)을 보여주고 승인받은 뒤 구현해줘.
