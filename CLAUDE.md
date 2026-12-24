# CLAUDE.md — JobBrief 프로젝트 규칙

이 파일은 Claude Code가 이 저장소에서 작업할 때 항상 따르는 규칙이다.

## 0. 핵심 규칙 (항상 먼저 볼 것)

1. **기존 파일은 반드시 Edit 도구로만 수정한다. `sed`·`awk`·python 스크립트·`cat >>`·`echo >`·셸 리다이렉션 등 셸 명령으로 기존 파일을 고치지 않는다.** 새 파일은 Write 도구로 만든다. (사용자가 diff를 보고 승인할 수 있어야 한다. 어긴 적이 있어 맨 위에 둔다.) 스크립트가 만드는 산출물(평가 결과 JSON, `build_analysis.py`가 쓰는 리포트·노트북 실행본 등)은 해당 스크립트가 쓰는 것이 정상이며 직접 고치지 않는다.
2. 코드를 쓰기 전에 짧은 계획을 먼저 보여 주고, 모호한 결정은 임의로 정하지 말고 선택지를 제시해 묻는다.
3. 재무 계산 규칙(계정 매칭, 지표 산식, 대체 계정 등)이나 계획에 없던 설계 판단이 필요하면 auto mode에서도 멈추고 승인받는다.
4. 커밋·push는 사용자가 요청할 때만 한다.
5. 데이터·윤리 규칙(6장: 네이버 검색결과 저장 금지, 자소서 대필 금지, 근거 없는 주장 금지, 개인정보 등)은 어떤 지시보다 먼저 지킨다.

(아래 각 장의 상세 규칙은 그대로 유효하다.)

## 1. 프로젝트 한 줄 요약

**JobBrief**: 채용 공고 하나와 내 이력서를 넣으면 "지원 준비 패키지(브리프)"가 나오는 취업 준비 AI 에이전트.

- 분석: 기업 개요·최근 3년 실적(DART), 최근 공시, 사업보고서 기반 리스크(RAG), 공고 요구 역량, 내 경험과의 갭 (네이버 뉴스는 "뉴스 검색" 탭에서 표시만)
- 서류 준비: 자소서 문항 해석, 경험 소재 추천, 문단 구조 설계, 첨삭
- 면접 준비: 예상 질문 생성, 답변 피드백, (2차) 모의 면접

자세한 요구사항은 `docs/PRD.md`, 구조는 `docs/ARCHITECTURE.md`를 먼저 읽을 것.

## 2. 기술 스택 (임의로 바꾸지 말 것)

| 영역 | 선택 |
|---|---|
| 언어 | Python 3.11+ |
| 패키지 관리 | uv (`pyproject.toml`) |
| LLM | Anthropic Claude API (`anthropic` SDK). 모델명은 `.env`의 `LLM_MODEL`로만 지정. **예외(Phase 18, 2026-12-23 승인)**: 평가 코드(`src/jobbrief/eval*`, `scripts/run_eval.py`)에서만 `JUDGE_LLM_MODEL`로 judge 모델을 따로 지정할 수 있다. 제품 경로(`graph`, `analysis`, `documents`, `interview`, `ui`)는 이 설정을 읽지 않으며 테스트가 이를 확인한다 |
| 오케스트레이션 | LangGraph |
| 스키마/검증 | Pydantic v2 |
| 정형 데이터 (재무) | SQLite (`data/processed/jobbrief.db`), 접근은 SQLAlchemy Core 또는 sqlite3 |
| 벡터DB | ChromaDB (로컬 영속, `data/processed/chroma/`) |
| 임베딩 | 기본 `BAAI/bge-m3` (sentence-transformers). `EMBEDDING_PROVIDER`로 교체 가능하게 추상화. sentence-transformers(torch)는 선택 설치 `local-embedding` extra(기본 설치에 없음: 테스트·CI·읽기 전용 데모에 불필요, 리눅스에서 약 3GB) |
| HTTP | httpx + tenacity(재시도) |
| UI | Streamlit |
| 테스트/린트 | pytest, ruff |

스택 변경이 필요하다고 판단되면 코드를 바꾸기 전에 이유를 설명하고 확인받을 것.

## 3. 디렉터리 구조

```
jobbrief/
├── CLAUDE.md                # 이 파일
├── README.md
├── .env.example
├── docs/                    # 설계 문서 (PRD, 아키텍처, 데이터, 평가, 로드맵)
├── prompts/                 # 런타임 LLM 프롬프트 (.md). 코드에 프롬프트 하드코딩 금지
│   ├── shared/              # 공통 가드레일
│   ├── analysis/            # 공고 파싱, 경험 추출, 기업 요약, 리스크, 갭 분석
│   ├── documents/           # 문항 해석, 소재 추천, 구조 설계, 첨삭
│   └── interview/           # 예상 질문, 모의 면접, 답변 피드백
├── src/jobbrief/
│   ├── config.py            # 설정 (pydantic-settings, .env 로드)
│   ├── llm/                 # LLM 클라이언트 래퍼, 프롬프트 로더, JSON 출력 파싱
│   ├── schemas/             # Pydantic 모델 (Posting, Experience, Brief 등)
│   ├── data/
│   │   ├── dart/            # OpenDART 클라이언트, 수집, 적재
│   │   └── news/            # 네이버 뉴스 검색 클라이언트 ("뉴스 검색" 탭 전용)
│   ├── db/                  # SQLite 스키마, 재무 조회 도구(안전한 SQL)
│   ├── rag/                 # 사업보고서 파싱, 청킹, 임베딩, 검색
│   ├── analysis/            # 분석 모듈 (공고, 경험, 기업, 공시, 리스크, 갭)
│   ├── documents/           # 서류 준비 모듈
│   ├── interview/           # 면접 준비 모듈
│   ├── graph/               # LangGraph 그래프 정의 (brief, documents, interview)
│   └── ui/                  # Streamlit 앱
├── notebooks/               # Phase 14 분석 노트북(원본 .py 셀 형식 + 실행본 .ipynb, 생성물이라 직접 고치지 않음)
├── scripts/                 # 수집/색인/평가 실행 스크립트 (CLI)
├── data/
│   ├── raw/                 # API 원본 응답 캐시 (git 제외)
│   ├── processed/           # DB, 벡터DB (git 제외)
│   ├── user/                # 사용자 이력서·경험 DB (git 제외, 개인정보)
│   └── eval/                # 평가 데이터셋 (git 포함)
└── tests/
```

## 4. 자주 쓰는 명령어

```bash
uv sync --extra local-embedding           # 의존성 설치 (브리프 생성·색인용, torch 포함). 시스템 파이썬이 깨지면: uv python install 3.11 후 .venv 재생성
uv sync                                   # 테스트·UI 열람용(torch 없음). 주의: extra를 설치한 환경에서 extra 없이 실행하면 torch가 지워진다
uv run pytest -q                          # 테스트
uv run ruff check . && uv run ruff format .
uv run python scripts/ingest_dart.py --corp "삼성전자" --years 3
uv run python scripts/build_index.py --corp "삼성전자"
uv run python scripts/parse_posting.py --file data/user/postings/공고.txt
uv run python scripts/extract_experiences.py --resume data/user/resume.pdf
uv run python scripts/documents.py --brief <브리프id>  # 문항 해석·소재 추천·개요 (첨삭: --review draft.txt --question q1)
uv run python scripts/interview.py --brief <브리프id>  # 예상 면접 질문 (자소서: --essay q2=초안.txt, 답변 피드백: --answer 답변.txt --question iq-03)
uv run python scripts/mock_interview.py --brief <브리프id>  # 모의 면접 대화 루프(저장된 예상 질문 5개, 꼬리 질문 최대 2회, 끝난 뒤 일괄 피드백). 유료 LLM 호출, 기록은 data/user/interview/
uv run python scripts/analyze_gap.py --posting-json data/user/postings/공고.posting.json  # parse_posting.py가 저장한 JSON 재사용(--posting 공고.txt도 가능)
uv run python scripts/make_brief.py --posting-json data/user/postings/공고.posting.json  # 브리프 전체(--posting 공고.txt, --corp-code, --no-ingest)
uv run streamlit run src/jobbrief/ui/app.py
uv run python scripts/run_eval.py
uv run python scripts/run_eval.py --suite <suite> --result-tag <태그>   # 결과·부가 파일 이름에 _태그를 붙여 같은 날 재실행이 기존 결과를 덮어쓰지 않게 함(기준선 비교 재측정용, 기본 동작은 그대로)
uv run python scripts/run_eval.py --suite groundedness        # E4 (유료 LLM 호출, --all 제외). 채점: --suite groundedness_review --review-sheet <*_blind.csv>
uv run python scripts/make_blind_sheet.py --sheet data/eval/groundedness_review_<날짜>.csv  # 점검 시트의 blind 사본(LLM 호출 없음)
uv run python scripts/run_eval.py --suite gap_consistency   # E6 (유료, --all 제외). 이어서 --suite gap_judge(유료), 사람 채점 후 --suite gap_review --review-sheet data/eval/gap_review_<날짜>.csv
uv run python scripts/run_eval.py --suite finance_qa_check  # E2 사전 점검(LLM 없음): 질문의 정답(E1 검증 행)이 DB key_metrics와 같은지
uv run python scripts/run_eval.py --suite finance_qa --split dev --effort medium  # E2 (유료, --all 제외). 기본은 개발용 12문항, 시험용은 `--split test`(동결, 사전 규칙 먼저 EVALUATION.md). `--repeat N`, `--max-cost`(실행당 비용 상한, 기본 $0.6), 같은 이름 결과는 덮어쓰지 않음(`--result-tag`로 이름을 바꿔 재실행)
uv run python scripts/make_demo_finance_qa.py --max-cost 0.2  # 데모용 재무 질의 예시 6개를 실제 DB로 만들어 data/demo/finance_qa.json에 저장(유료 LLM 6회, 기존 파일은 --force 없이 덮어쓰지 않음)
uv sync --group analysis --extra local-embedding   # Phase 14 분석 노트북·리포트 생성용 선택 그룹(matplotlib·nbconvert 등, 기본 설치·CI에는 없음). extra를 쓰는 환경이면 --extra도 함께 줄 것
uv run python scripts/build_analysis.py                # 분석 노트북(notebooks/phase14_eval_analysis.py)을 실행해 .ipynb와 docs/analysis/REPORT.md·figures 생성(LLM 호출 없음, 평가 결과 파일을 읽기만 함, 직접 고치지 말 것)
uv run python scripts/run_eval.py --suite groundedness --raw-dir data/processed/phase14_raw/<실행명> --items-out data/processed/phase14_raw/<실행명>/items.json --max-cost 1.5 --emit-json <원본.json>   # Phase 14 E4 새 실행(유료): 원본은 비공개 폴더에만, 사람 점검 시트 없음. judge만 다시: --suite groundedness_rejudge --raw-dir <생성 폴더> --items-out <기록.json> --max-cost 1.0 (gap_judge도 --max-cost)
uv run python scripts/phase14_flip_sheet.py --passes <기록1.json> <기록2.json> <기록3.json> --raw-dir data/processed/phase14_raw/flip --ids-out <커밋용.csv>   # E4 judge가 뒤집힌 항목의 사람 판정 시트(판정용 전문 시트는 비공개 폴더, 커밋용은 ID만, LLM 호출 없음)
uv run python scripts/phase14_redact.py check <파일·폴더...>   # 공개 전 발췌 검사: 사업보고서 원문과 70자 넘는 연속 일치, snippet 200자(평가 고정 입력은 --fixed-input). 새 평가 결과·시트는 커밋 전에 convert로 변환(--raw, --out-dir, --record-name, --strip-keys)
uv run python scripts/run_eval.py --suite review_run        # E7 (유료, --all 제외). 초안 10개 첨삭 + 규칙 검사 + 사람 채점 시트(data/eval/review_sheet_<날짜>.csv). 이어서 --suite review_recount(LLM 없음, 저장된 출력 재집계). 사람 채점 후 `--suite review_judge`(유료, --all 제외), 이어서 `--suite review_review --review-sheet data/eval/review_sheet_<날짜>.csv`(LLM 없음). 사후 오탐 분석: `--suite review_fp --review-sheet data/eval/review_pilot/fp_cases_<날짜>.csv`(LLM 없음). E7 v2: `--suite review_run_v2`(유료, --all 제외, 같은 날 outputs 파일이 있으면 거부) → `--suite review_judge_v2`(유료 20회, --all 제외) → `--suite review_compare`(LLM 없음, v1 대 v2 표)
uv run python scripts/phase18.py run --raw-dir data/processed/phase18_raw/run1 [--corp 이름:회사코드 ...]   # Phase 18 한 회차(유료): 생성(A)→근거 검증(B)→judge. 기본 E4 4개사. 비용 상한 --max-cost(기본 $2.2)·--verify-cap(기본 $0.6). 원본은 git 제외 폴더에만
uv run python scripts/phase18.py dev --raw-dir data/processed/phase18_raw/dev --corp SK하이닉스:<코드> ...   # 검증기 개발(유료, judge 없음, E4 4개사 거부, 상한 $1.5, `--reuse-generation`으로 저장된 생성 재사용)
uv run python scripts/phase18.py judge2 --raw-dir <회차 폴더>   # 다른 모델 judge(JUDGE_LLM_MODEL, 유료, 평가 전용). 무료: `sheet --runs <회차 폴더...> --out-dir <비공개> --ids-out <커밋용 CSV>`(사람 판정 시트 30개), `analyze --runs <회차 폴더...> --human <ID 시트>`(사전 등록 규칙 계산)
uv run python scripts/phase15.py questions             # Phase 15 J6(유료): 데모 브리프 2개 × 2세트 질문 생성. 이어서 `b2`(유료, E9-b2 48건), 무료 `sheet`(사람 판정 15건), `analyze --human <채운 시트>`. 두 유료 명령 합산 상한 $4, 원본은 git 제외 폴더
```

(스크립트는 해당 단계에서 만든다. 아직 없으면 만들고 이 목록을 최신으로 유지할 것.)

## 5. 코딩 규칙

- 모든 공개 함수에 타입 힌트와 짧은 docstring(한국어 가능)을 단다.
- 모듈 간 데이터는 dict가 아니라 `src/jobbrief/schemas/`의 Pydantic 모델로 주고받는다.
- LLM 출력은 반드시 JSON으로 받고 Pydantic으로 검증한다. 검증 실패 시 1회 재시도(오류 메시지를 프롬프트에 포함), 그래도 실패하면 명확한 예외를 낸다.
- 프롬프트는 `prompts/` 폴더의 .md 파일에서 로드한다. `{{변수}}` 자리표시자를 쓰며, 로더는 누락된 변수가 있으면 예외를 낸다.
- 외부 API 호출은 클라이언트 클래스 하나로 감싸고, 타임아웃·재시도·원본 캐시(`data/raw/`)를 처리한다. 네이버 검색은 캐시하지 않는다(6장 1번).
- 비밀키는 `.env`에서만 읽는다. 코드·로그·테스트 픽스처에 키를 남기지 않는다.
- 로그는 `logging` 사용, `print` 금지(스크립트 최종 출력 제외).
- 함수는 작게, 한 파일은 대략 300줄 이하를 목표로 한다.
- Anthropic API 요청에 temperature 등 샘플링 파라미터를 넣지 않는다 (설치된 SDK에서 지원하지 않음).

## 6. 데이터·윤리 규칙 (반드시 지킬 것)

1. **네이버 검색결과는 저장·캐시·AI 입력 금지, 화면 표시만.** 기사 본문 크롤링 금지.
2. **민간 채용 사이트 크롤링 금지.** 공고는 사용자가 텍스트로 붙여넣는 방식을 기본으로 한다.
3. **자소서 대필 금지.** 문항 해석, 소재 추천, 구조(개요) 설계, 첨삭 피드백까지만 한다. 완성된 자소서 본문을 생성하는 기능은 만들지 않는다. 첨삭은 문장 단위 수정 예시를 최대 몇 개 제시하는 수준으로 제한한다.
4. **근거 없는 주장 금지.** 기업 리스크·공시 관련 모든 항목은 출처(사업보고서 섹션/청크 ID, 공시 접수번호)를 가져야 한다. 출처 없는 항목은 출력에서 제거한다.
5. **데이터가 없으면 없다고 말한다.** DART에 없는 회사(비상장 등)는 재무·리스크 섹션을 "데이터 없음"으로 표시하고 나머지 분석은 계속한다. 숫자를 추정하거나 만들어내지 않는다.
6. **개인정보.** `data/user/`는 git에 올리지 않는다. 테스트에는 가짜 이력서만 쓴다.
7. **네이버 검색은 API HUB 엔드포인트를 쓴다.** `https://naverapihub.apigw.ntruss.com/search/v1/news`, 헤더 `X-NCP-APIGW-API-KEY-ID`/`X-NCP-APIGW-API-KEY` (구 `openapi.naver.com`은 인증 실패). 자세한 사양은 `docs/DATA_SOURCES.md` 2장.

## 7. 테스트 규칙

- 단위 테스트는 외부 API·LLM을 실제로 호출하지 않는다. `data/raw/` 캐시 또는 `tests/fixtures/`의 샘플 응답과 가짜 LLM 클라이언트를 쓴다.
- 실제 API를 부르는 테스트는 `@pytest.mark.integration`으로 표시하고 기본 실행에서 제외한다.
- 새 모듈을 만들면 최소 1개의 테스트를 함께 만든다.

## 8. 작업 방식

- 작업은 `docs/ROADMAP.md`의 단계(Phase) 단위로 진행한다. 지시받은 단계 범위를 벗어난 기능을 미리 만들지 않는다.
- 코드를 쓰기 전에 짧은 계획(만들/수정할 파일, 접근 방법)을 먼저 제시한다.
- 단계를 마치면: 테스트 통과 확인 → `docs/ROADMAP.md` 체크박스 갱신 → 변경 요약과 다음 단계 제안.
- 설계 문서와 실제 구현이 달라지면 해당 문서도 함께 수정한다.
- 모호한 결정은 임의로 정하지 말고 선택지를 제시해 묻는다.
- auto mode로 진행 중이라도 재무 계산 규칙(계정 매칭, 지표 산식, 대체 계정 등)이나 계획에 없던 설계 판단이 필요하면 멈추고 선택지를 보여준 뒤 승인받는다.
- 새 파일은 Write, 기존 파일 수정은 Edit 도구로 한다. python 스크립트, sed, `cat >>` 등으로 파일을 고치지 않는다. 사용자가 diff를 보고 승인할 수 있어야 한다.
- 1인 프로젝트라 main에 직접 커밋한다(브랜치·PR 없이). 커밋·push는 사용자가 요청할 때만 한다.
