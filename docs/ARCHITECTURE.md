# 아키텍처 — JobBrief

## 1. 전체 구조

```
                ┌──────────────── Streamlit UI ────────────────┐
                │  [분석 탭]      [서류 탭]       [면접 탭]       │
                └──────┬──────────────┬──────────────┬─────────┘
                       │              │              │
              brief_graph      documents_graph  interview_graph   (LangGraph)
                       │              │              │
     ┌─────────────────┼──────────────┴──────────────┘
     │                 │
     ▼                 ▼
 analysis/*        경험 DB (data/user/experiences.json)
     │
     ├── data/dart  ──► SQLite (재무·기업·공시)      ◄── 재무 조회 도구 (SELECT 전용)
     ├── rag        ──► ChromaDB (사업보고서 청크)   ◄── 리스크 검색 도구

 ui/tab_news ──► data/news ──► 네이버 뉴스 API   ("뉴스 검색" 탭 전용: 표시만, 저장·AI 입력 없음)
```

### 데이터 성격에 따른 처리 방식

| 데이터 | 성격 | 처리 | 이유 |
|---|---|---|---|
| 재무제표 | 정형, 정확한 숫자 | 사전 적재 → SQL 조회 | 숫자는 LLM이 아니라 DB가 답해야 정확함 |
| 사업보고서 | 비정형 장문, 연 1회 갱신 | 사전 색인 → 벡터 검색(RAG) | 길고 잘 안 바뀜 |
| 공시 목록 | 반정형, 수시 갱신 | 요청 시 API 조회 (캐시 1일) | 최신성 |
| 뉴스 검색결과 | 제3자 데이터, 약관상 저장·AI 입력 금지 | 검색 시 API 조회, 세션 메모리에 최대 24시간, 화면 표시만 | 특약 1.2~1.4 (`DATA_SOURCES.md`) |
| 공고·이력서 | 사용자 입력 | LLM 구조화 추출 | 형식이 제각각 |

## 2. LangGraph 그래프

### 2.1 brief_graph (분석)

```
parse_posting
     │
resolve_company ──(후보 여러 개)──► interrupt: 사용자 선택
     │
prepare_company_data   (없는 회사 적재·색인)
     │
     ├──► news_branch (서브그래프)                              ┐
     │       └─ news_digest      (DART 공시 목록, LLM 없음)      │
     │                                                          ├─ 병렬
     └──► gap_branch (서브그래프)                               │
             ├─ company_snapshot (DART 개황 + 재무 SQL)  ┐       │
             ├─ risk_analysis    (사업보고서 RAG)         ├ 병렬  │
             └─ load_experiences (경험 DB)               ┘       │
                      │                                         │
                  gap_analysis   (공고 요구 역량 × 경험)          ┘
     │
key_summary   (브리프 전체 → "꼭 기억할 3가지", 근거 ID 검증)
     │
assemble_brief  → JobBrief (JSON) → 저장
```

- **뉴스는 AI 파이프라인에 없다(2026-12-17)**: 네이버 검색 API 약관이 결과의 저장·AI 입력을 금지해 뉴스 수집·정제·요약을 삭제했다. "요즘 이 회사는"은 `analysis/disclosures.build_disclosure_digest`가 만드는 DART 공시 목록(접수일·제목·링크, 최신순, LLM 없음)이다. 노드 이름 `news_digest`와 필드 이름 `JobBrief.news`는 저장 파일 호환을 위해 그대로 둔다. 뉴스를 쓰던 때 저장한 브리프·예상 질문의 뉴스 파생분은 읽을 때 뺀다(`analysis/news_policy.py`). 네이버 검색결과는 "뉴스 검색" 탭(`ui/tab_news.py`)만 다루며, 다른 모듈이 뉴스 클라이언트를 import하지 않는 것을 테스트로 확인한다.
- **근거 우선순위**: 핵심 요약의 최근 이슈와 면접의 회사 이슈 질문은 사업보고서의 리스크·사업 방향이 주 근거이고 공시 제목은 보조다. 사업보고서 근거가 있는데 공시만 근거로 든 항목은 코드가 버린다.
- 실제 노드 순서는 `parse_posting → resolve_company → prepare_company_data → [news_branch ∥ gap_branch] → key_summary → assemble_brief`이고, `gap_branch`는 `[company_snapshot ∥ risk_analysis ∥ load_experiences] → gap_analysis`다. `key_summary`는 비핵심 노드라 실패하면 핵심 요약만 비운다.
- **가지를 서브그래프로 나눈 이유(2026-12-16)**: LangGraph는 같은 단계(superstep)의 노드가 모두 끝나야 다음 단계를 시작한다(`add_edge([snapshot, risk], gap)`처럼 의존성만 줄여도 가장 느린 `news_digest`를 기다린다). 갭 분석은 `news_digest`의 결과를 쓰지 않으므로 두 가지를 각각 서브그래프로 묶어 부모 그래프의 같은 단계에서 병렬로 돌리면 갭이 기다리지 않는다(당시 `news_digest`는 뉴스를 LLM으로 요약했고, 지금은 공시 조회만 해서 이득은 거의 없다). 서브그래프는 래퍼 노드(`_branch_runner`)가 호출하고 자기 가지가 만든 키만 부모에 돌려준다(같은 상태 키를 두 병렬 노드가 쓰지 않게). 효과는 E8에서 같은 회차의 노드 시간으로 옛 구조의 임계 경로를 계산해 짝지어 비교했고 p50 약 0.9초 단축(모델 추정)이었다(`EVAL_LOG.md`).
- 금액 표기는 코드가 정리한다(`analysis/amounts.py`: 백만원 → 억/조 환산). 리스크는 `category`(business/financial)로 사업위험을 앞에 정렬하고, 회사 요약의 "무슨 회사인가"는 사업보고서 II.1 사업의 개요 청크(인용 포함)로 쓴다. on-demand 적재·색인은 `resolve_company`가 아니라 별도 노드 `prepare_company_data`에 둔다(interrupt 재개 시 interrupt가 있던 노드가 처음부터 다시 실행되므로, 느린 작업을 그 안에 두면 반복된다).
- 공고 파싱·브리프 조립만 핵심 노드(실패 시 중단). 나머지는 실패해도 해당 섹션만 비우고 `errors`에 기록한다.
- 노드는 시작/완료/오류 때 `BriefEvent`(`deps.on_event` 콜백)를 낸다. 완료 이벤트의 `update`에 그 섹션의 결과가 실려 UI가 섹션이 끝나는 대로 순차 표시할 수 있다(병렬 노드는 서로 다른 스레드에서 호출하므로 콜백은 스레드 안전해야 함).
- 체크포인터는 개발 중 메모리(`InMemorySaver`)이고 `schemas`의 Pydantic 모델을 msgpack 허용 목록에 등록한다. interrupt 재개는 `thread_id`로 한다.
- `resolve_company`에서 DART 매칭 실패 시 `data_availability.dart = False`로 두고 재무·리스크 노드는 "데이터 없음"을 반환한다. 회사를 특정하지 못한 이유는 `company_resolution`("not_found" = DART에 없음, "user_none" = 후보 선택 화면에서 "해당 없음", "" = 특정됨 또는 모름)에 기록하고, UI가 "데이터 없음"의 실제 원인 하나를 보여주는 데 쓴다. 회사가 특정되지 않으면 "요즘 이 회사는"은 공시를 조회하지 않았다고 표시한다. 이 필드 도입 전에 저장된 브리프는 ""라서 원인을 알 수 없을 때의 기본 문구로 표시된다.
- 회사가 DART에 있지만 아직 적재되지 않았으면 그 자리에서 적재(on-demand ingest)한다. 시간이 걸리므로 UI에 진행 상태를 보여준다.

### 2.2 documents_graph (서류)

```
interpret_questions → match_materials → design_outline → (사용자 작성) → review_essay
```

- 그래프는 앞의 세 노드만 담고(`run_documents`), `review_essay`는 초안이 생긴 뒤 `scripts/documents.py --review`(또는 함수 직접 호출)로 따로 부른다. interrupt가 없어 체크포인터를 쓰지 않는다.
- 문항 해석은 핵심 노드(실패 시 중단). 소재 추천이 실패하면 빈 계획으로 계속하고, 개요는 문항마다 실패를 `errors["outline:qN"]`에 따로 기록한다.
- 코드가 보장하는 것: 문항 해석의 회사 연결 포인트는 브리프에 있는 출처 제목만 허용, 소재 추천의 경험 ID 검증과 1순위 중복 감지(1회 재배분 → 남으면 경고), 개요의 메모 길이·문장형 종결 비율 경고와 비율 합 100 보정, 첨삭의 글자 수 계산·수정 예시 3개 제한(초안에 없는 원문·200자 초과 제안은 제거).

### 2.3 interview_graph (면접)

```
generate_questions → (사용자 답변) → review_answer → (P2) follow_up_question 루프
```

- 질문 번호(`iq-01`…)는 생성할 때마다 다시 시작하므로 `run_interview`가 세트 ID(`set_id`)를 붙인다. 화면의 답변 피드백은 `{brief_id}.answer-{question_id}.{set_id}.json`에 같은 ID와 함께 저장하고, 현재 세트 것만 읽는다(`ui/state.py`의 `load_answer_review`). 세트 ID 없이 저장된 옛 피드백은 지우지 않고 무시한다.
- 그래프는 `generate_questions` 노드 하나(핵심 노드, 실패 시 중단)만 담는다(`run_interview`). `review_answer`는 답변이 생긴 뒤 `scripts/interview.py --answer`(또는 함수 직접 호출)로 따로 부르고, 모의 면접은 `interview/mock.py`의 `MockSession`이 맡는다(CLI는 `scripts/mock_interview.py`, 화면은 3면의 "모의 면접" 방식 `ui/tab_mock.py`).
- 코드가 보장하는 것: 질문의 `related`는 브리프에 있는 출처(ref → Citation)·경험 ID·자소서 문항 ID만 허용, 회사 이슈 질문은 인용이 없으면 제거, gap_probe는 갭 분석의 partial/none 역량만 대상(역량당 최대 2개, 없으면 0개), 카테고리별 개수(부족분 1회 재요청·초과분 절단·그래도 모자라면 `notes`), 문자 2-gram 자카드 0.5 이상인 유사 질문 제거.
- 답변 피드백: 분량(글자 수, 분당 300~350자 기준 낭독 시간, 적정 60~90초)은 코드가 계산해 프롬프트(`answer_stats`)에 준다. 꼬리 질문은 정확히 2개, 개선 포인트는 4개까지, 구조 제안이 문장형 답안이면 `notes`에 경고한다. 모범 답안은 만들지 않는다.
- 모의 면접(Phase 13, 2026-12-23): 질문 5개는 저장된 예상 질문 세트에서 `mock_select.select_questions`가 분류별로 돌려 가며 뽑는다(LLM 호출 없음). 다음 준비 질문은 LLM이 바꾸지 않고 그대로 사용, 꼬리 질문 상한(2회)은 LLM 판단과 무관하게 코드가 적용(면접관 호출 수도 질문 수 × 3 이하), 면접 중에는 피드백하지 않고 종료 후 답변별 피드백(`review_answer`)을 모아 점수 평균·최약 항목·반복 지적을 집계한다. 면접관은 `effort=medium`으로 부르고 프롬프트 v2는 꼬리 질문의 근거를 지원자의 직전 답변으로만 제한한다(회사 사실은 이미 근거 검증된 준비 질문에만 있다). 면접관 호출이 실패하면 방금 낸 답변은 대화에서 빼서 다시 보낼 수 있게 하고, 답변은 2,000자까지 받는다. 한 판은 `{브리프 ID}.mock-{시작 시각}.json`(`MockRecord`)로 턴마다 같은 파일에 저장되어 `MockSession.resume`으로 이어서 할 수 있다(`data/user/`, git 제외). 평가용 코드 검사 C1~C4는 `mock_checks.py`(`EVALUATION.md` E9). 화면은 3면 위쪽의 연습 방식 버튼("질문별 연습" / "모의 면접")으로 고르고, 데모 모드에서는 저장된 한 판을 "다음 발화 보기"로 한 발화씩 다시 보여 준다(LLM·저장 없음, 입력창 비활성).

### 상태(State)

각 그래프는 TypedDict 또는 Pydantic 기반 state를 쓰며, 공통으로 `brief: JobBrief | None`, `experiences: list[Experience]`를 가진다.

## 3. 핵심 스키마 (`src/jobbrief/schemas/`)

```python
class Citation(BaseModel):
    source_type: Literal["business_report", "disclosure", "news"]
    title: str                  # 섹션명 / 공시명 / 기사 제목
    ref: str                    # chunk_id / 접수번호(rcept_no) / URL
    date: str | None = None
    snippet: str | None = None  # 사업보고서 청크 일부(최대 200자). "news" 유형은 예전 파일 호환용

class Requirement(BaseModel):
    name: str
    category: Literal["hard_skill", "soft_skill", "domain", "certificate", "experience"]
    required: bool              # 필수 / 우대
    evidence_text: str          # 공고 원문 근거 구절

class PostingAnalysis(BaseModel):
    company_name: str
    job_title: str
    responsibilities: list[str]
    requirements: list[Requirement]
    essay_questions: list[EssayQuestion]   # {id, text, char_limit}
    deadline: str | None
    keywords: list[str]

class Experience(BaseModel):
    id: str                     # 한 번 부여되면 불변. 삭제 후에도 재사용하지 않음(experiences.json의 next_id)
    source_excerpt: str | None  # 근거가 된 이력서 원문 일부(환각 확인용)
    title: str
    type: Literal["project", "internship", "work", "activity", "education", "certificate", "award", "other"]  # certificate = 자격증·어학
    period: str | None
    role: str | None
    situation: str | None
    actions: list[str]
    results: list[str]          # 수치 결과 우선
    skills: list[str]

class FinancialYear(BaseModel):
    year: int
    revenue: int | None         # 원 단위
    operating_income: int | None
    net_income: int | None
    total_assets: int | None
    total_liabilities: int | None
    total_equity: int | None
    net_income_owners: int | None    # 지배기업 소유주 귀속 당기순이익
    net_interest_income: int | None  # 순이자이익(금융업일 때만)
    fs_div: Literal["CFS", "OFS"]    # 연결/별도
    revenue_is_proxy: bool           # 매출 대신 대체 계정(영업수익 등)을 썼는지
    revenue_label: str | None        # 매출로 쓴 계정명 / "금융업: 매출 계정 없음"
    operating_margin: float | None   # 코드에서 계산 (LLM 계산 금지)
    debt_ratio: float | None

class CompanySnapshot(BaseModel):
    corp_code: str | None
    profile: dict               # 대표자, 설립일, 업종, 주소, 홈페이지 등
    financials: list[FinancialYear]
    fs_basis: Literal["CFS", "OFS"] | None   # 연결/별도
    summary: str                # LLM 요약 (숫자는 financials에서만 인용)
    talking_points: list[str]   # 면접·자소서에서 활용할 포인트
    available: bool             # 재무 데이터가 있어 요약했는지

class NewsTopic(BaseModel):
    category: Literal["business", "finance", "people_org", "risk_issue", "esg", "other"]
    headline: str
    summary: str
    citations: list[Citation]

class RiskItem(BaseModel):
    title: str
    description: str
    relevance_to_job: str | None
    citations: list[Citation]   # 최소 1개 필수

class RiskAnalysis(BaseModel):  # analyze_risks() 반환. 보고서가 없으면 available=False + 빈 목록
    risks: list[RiskItem]
    business_direction: list[RiskItem]
    available: bool
    report_year: int | None

class GapItem(BaseModel):
    requirement: str
    strength: Literal["strong", "partial", "none"]
    evidence_experience_ids: list[str]
    reasoning: str
    suggestion: str | None      # partial/none일 때 보완 방법

class GapAnalysis(BaseModel):   # analyze_gap() 반환
    gaps: list[GapItem]
    fit_summary: str

class JobBrief(BaseModel):
    id: str
    created_at: datetime
    posting: PostingAnalysis
    company: CompanySnapshot
    news: NewsDigest                     # DART 공시 목록(DisclosureItem). topics는 예전 파일 호환용
    risks: list[RiskItem]
    business_direction: list[RiskItem]   # 같은 구조 재사용 (title, description, citations)
    report_year: int | None              # 리스크·사업 방향 근거 사업보고서 연도
    gaps: list[GapItem]
    fit_summary: str
    data_availability: dict[str, bool]   # dart, report, news, experiences
    company_resolution: str              # "not_found" | "user_none" | "" (회사 미특정 이유)
    errors: dict[str, str]               # 실패한 노드 → 메시지 (부분 실패 허용)
    timings: dict[str, float]            # 노드별 소요 시간(초)
```

## 4. 저장소 설계

### SQLite (`data/processed/jobbrief.db`)

```sql
CREATE TABLE companies (
  corp_code TEXT PRIMARY KEY, corp_name TEXT, corp_name_eng TEXT,
  stock_code TEXT, ceo_nm TEXT, corp_cls TEXT, induty_code TEXT,
  est_dt TEXT, adres TEXT, hm_url TEXT, updated_at TEXT
);

CREATE TABLE financial_statements (
  corp_code TEXT, bsns_year INTEGER, reprt_code TEXT, fs_div TEXT,
  sj_div TEXT,           -- BS, IS, CIS, CF, SCE
  account_id TEXT, account_nm TEXT,
  thstrm_amount INTEGER, currency TEXT,
  PRIMARY KEY (corp_code, bsns_year, reprt_code, fs_div, sj_div, account_id, account_nm)
);

CREATE TABLE disclosures (
  rcept_no TEXT PRIMARY KEY, corp_code TEXT, report_nm TEXT,
  rcept_dt TEXT, flr_nm TEXT, fetched_at TEXT
);

-- key_metrics는 SQL 뷰가 아니라 db/metrics.py의 get_key_metrics()로 구현한다(계정 매칭 규칙이
-- 코드 상수라서). SQL 도구(Phase 4)에 뷰가 필요해지면 그때 추가한다.
```

### 재무 조회 도구 (안전한 SQL)

- P0: 미리 정의한 함수 `get_key_metrics(corp_code, years)`만 사용
- P1(Phase 12, 구현됨·평가 전): 자연어 → SQL. LLM은 질문마다 1회 호출해 SQL과 열 표시 정보(JSON)만 만들고, 표·문장은 코드가 DB 결과로 만든다(`analysis/finance_qa.py`, `finance_render.py`). 안전장치는 겹겹이 둔다(`db/safe_sql.py`).
  1. sqlglot: 한 문장 `SELECT`만, 주석 금지, **허용한 구문 노드만**(나눗셈·`UNION`·`WITH`·윈도·표 함수·스키마 한정자 거부), 표·열·함수 허용 목록
  2. 바깥 `LIMIT`을 코드가 정함(상한 50행), 검증한 AST를 다시 SQL로 만들어 실행
  3. 실행은 실제 DB가 아니라 **허용 표만 복사한 메모리 DB**(`db/sandbox.py`: `companies`, `key_metrics`, `financial_statements`. 열 이름은 `year`·`amount`로 통일)에서 `query_only` + SQLite 인가 콜백(허용 표·열·함수의 읽기만) + 시간 상한 2초
  - `key_metrics` 표는 `get_key_metrics()`(E1로 검증된 계정 매칭·비율 계산) 결과를 담는다. 비율·증감률은 SQL이 아니라 코드(`ratio_percent`, `growth_percent`)가 `calcs`로 계산한다.
  - 표 열 라벨은 숫자를 못 담는다(LLM이 쓴 글이 한 줄 답에 들어가므로 숫자가 든 라벨은 코드가 버린다). SQL 거부·오류가 나도 LLM에게 고쳐 쓰게 하지 않는다(측정을 단순하게).

### ChromaDB

- 컬렉션: `business_reports`
- 메타데이터: `corp_code, corp_name, rcept_no, rcept_dt, bsns_year, section_path, subheading, chunk_id, embedding_model`
  (`subheading`은 가장 가까운 굵은 소제목, 없으면 빈 문자열)
- 파싱(`rag/report_parser.py`): DART XML은 이스케이프 안 된 `&`·`<제 목>` 때문에 `xml.etree`로 파싱되지 않아 `html.parser` 기반 트리를 쓴다. `SECTION-1/2/3` 계층, `LIBRARY`는 투명 래퍼, 굵은 `P`(`USERMARK`에 `B`)는 소제목.
- 색인 범위: 기본 II(사업의 내용)·IV(경영진단)·XI(투자자 보호 사항). `INDEX_CHAPTERS` 또는 `--chapters II,IV,XI,III`/`all`로 변경하며 II는 항상 포함(보고서 검증용). 삼성전자 374→122, 이마트 457→226, 신한지주 889→527청크, 재색인 소요 639→169초, 452→206초, 1,160→470초
- 항상 제외: `【…】` 확인서, 목차·첨부서류 목록. 기본 제외(`--include-financial-detail`로 포함): 재무제표 본문·주석, `XII. 상세표`
- 소제목 계층: 굵은 `P`를 번호 체계 순위(`1.` > `가.` > `1)` > `가)` > `(1)` > `(가)` > `①` > 번호 없는 이름)로 쌓아 `나. 주요 재무위험관리 > (3) 유동성위험` 형태로 저장한다. 같거나 상위 단계가 나오면 하위를 걷어내며 섹션이 바뀌면 초기화한다
- 표: `열1 | 열2` 텍스트로 평탄화, 50행 초과는 앞 50행만 남기고 생략 표시, 셀 3개·120자 이하의 레이아웃 표는 본문으로 합침
- 청킹: 섹션 경계 우선, 목표 900자, 겹침 120자(`CHUNK_SIZE`, `CHUNK_OVERLAP`), 굵은 소제목 변경은 청크가 40% 이상 찼을 때 경계로 사용. 임베딩 입력은 `[회사 | 연도 | 섹션 경로 > 소제목]` 헤더 + 본문
- 정정본: `[기재정정]`이 있으면 최신 정정본을 쓰되 핵심 섹션(II. 사업의 내용)이 없으면 원본으로 폴백. `[첨부정정]`·`[첨부추가]`는 무시
- 검색: 색인된 보고서 중 최신 보고서만 대상(`rcept_no`로 지정 가능). 저장소는 하나의 임베딩 모델만 허용(불일치 시 예외)
- 중복 제거(`rag/dedup.py`): 본문 단어 3-gram 겹침 계수 ≥ 0.8이면 점수 높은 청크만 남기고, 제거된 만큼 다음 후보로 k를 채운다
- 리스크 검색(`retrieve_risks`): 사업위험(수요·가격·경쟁·고객·원재료) 5 + 규제·법적 3 + 재무위험 2 = 10개 쿼리. 문장형 질문에 "위험"이 들어가면 재무위험 청크로 쏠려 명사형 표현을 쓴다. 삼성전자 결과 25건: 사업 11 / 규제·법적 8 / 재무 6

## 5. LLM 호출 원칙

- 모든 프롬프트는 `prompts/` 파일에서 로드하고 `prompts/shared/guardrails.md`를 시스템 프롬프트 앞에 붙인다.
- 출력은 JSON. Pydantic 검증 실패 시 오류 메시지를 넣어 1회 재시도.
- 숫자 계산(이익률, 부채비율, 증감률)은 코드가 하고 LLM은 해석만 한다.
- 인용(citations)은 LLM이 만들지 않고, 검색 결과에서 받은 ID 중에서 고르게 한다. 코드에서 존재하지 않는 ID를 걸러낸다.

## 6. 디렉터리 상세

```
src/jobbrief/
├── config.py
├── logging_setup.py
├── llm/        client.py(JSON 추출·검증·재시도 포함), prompt_loader.py, fake.py(테스트용)
├── schemas/    citation.py, report.py, posting.py, experience.py, company.py, news.py, brief.py, documents.py, interview.py
├── data/dart/  client.py, corp_codes.py, ingest.py, report_fetcher.py
├── data/news/  client.py (뉴스 검색 탭 전용, 캐시 없음)
├── db/         schema.sql, connection.py, metrics.py, sandbox.py(질의용 메모리 DB·허용 목록), safe_sql.py(SQL 검증·실행)
├── rag/        report_parser.py, chunker.py, embedder.py, store.py, retriever.py, dedup.py, indexer.py
├── analysis/   posting.py, experience.py, company.py, news_policy.py, disclosures.py, risk.py, gap.py, finance_qa.py(재무 질의 파이프라인), finance_render.py(표기·한 줄 답·거절 문구)
├── documents/  interpret.py, materials.py, outline.py, review.py, context.py(프롬프트용 브리프 요약), notes.py(2면 각주 번호, 화면·마크다운 공용), render.py(마크다운)
├── interview/  questions.py, review.py, mock.py, mock_select.py(질문 선택), mock_checks.py(E9 코드 검사), mock_store.py(기록 저장)
├── eval_analysis/  stats.py(Wilson·Fisher·κ·부트스트랩, scipy 없이), analyses.py(저장된 결과 파일 → 재분석 표), redact.py·files.py(공개 전 발췌 변환·70자 연속 일치 검사, Phase 14)
├── graph/      brief_graph.py, deps.py, render.py, footnotes.py(근거 ID·출처 제목 → 각주, 화면·마크다운 공용), experience_names.py(경험 ID → 제목, 표시 때만), state.py, documents_graph.py, interview_graph.py
└── ui/         app.py(진입점), tab_analysis/tab_documents/tab_interview/tab_news.py, experience_editor.py("내 경험" 탭),
                sidebar.py(API 키 상태·저장된 브리프 목록), headline.py(1면 머리기사), sections.py(경제면·공시 단신), finance_qa.py(경제면 아래 "숫자로 물어보기": 질의창·결과 표·접힌 SQL·출처, 데모는 저장된 예시 버튼만), commentary.py(해설·칼럼), page_notes.py(1면 각주 번호·출처 목록 HTML), documents_column.py(2면 본문·취재 수첩), interview_column.py(3면 질문·편집자 의견·면접 전 체크), desk.py(2·3면 두 단 배치), components.py(출처 링크·배지·진행 표시), notice.py(안내·완료·주의·오류 상자),
                runner.py(그래프 실행 스레드·이벤트 큐), state.py(캐시·저장 파일·브리프 표시 이름)

UI 구성: 탭 4개(분석 · 서류 준비 · 면접 준비 · 내 경험). 사이드바는 저장된 브리프 목록("회사 · 직무 · 날짜")과 맨 아래 상표 표기·"연결" 점(키마다 하나, 설정됨 초록·없음 빨강, 마우스를 올리면 이름, 값은 노출 안 함)만 둔다. 키가 없을 때만 본문에 경고 상자를 띄우고, 데모에는 연결 표시와 경고가 없다. DART 자료가 없는 회사는 원인(매칭 실패·선택 안 함·공시 없음·사업보고서 재무 없음)을 머리기사 1·2칸과 경제면에 적고 "숫자로 물어보기"를 숨긴다. 1면은 머리기사, 3단(경제면·해설·칼럼), 공시 단신, 출처 순이고, 갭은 역량별 한 줄(충족·일부·부족)에 판단 근거·구분·근거 경험을 접기로 둔다. 2면은 작은 제호 아래 문항 버튼, 본문(문항 해설·문단 설계·첨삭, 720px)과 취재 수첩(소재·회사 연결 포인트) 두 단, 출처 순이다. 회사 연결 포인트는 출처 제목을 브리프 안 항목에서 찾은 것만 보이고, 각주 번호는 고른 문항 기준이다(마크다운은 문서 전체에서 이어짐). 3면은 작은 제호 아래 분류 버튼, 본문(질문별 묻는 이유·답변 재료, 고른 질문의 답변 입력과 편집자 의견, 720px)과 "면접 전 체크"(연습 현황·외워 갈 것) 두 단, 출처 순이다. 연습 현황은 현재 질문 세트에서 피드백을 받은 질문 수다. 창이 좁으면 2·3면의 보조 단은 본문 아래로 내려간다.

Phase 15: 답변 피드백의 구조 제안이 검사(80자 초과·완결 문장)에 걸리면 1회만 다시 요청해 구조 제안만 바꾼다. 예상 질문은 경험에서 확인되지 않는 전제가 있으면 `notes`에 번호를 남긴다(`interview/premise.py`, 질문은 지우지 않음). 화면에서는 이 경고만 접힌 "상세: 질문 전제 확인"에 두고 다른 안내는 그대로 보인다(마크다운 저장본은 "참고"에 함께 적는다). 금융업(업종코드 64~66, `64992`는 순이자이익이 있을 때만)은 화면 표와 마크다운 다운로드의 부채비율 아래에 비교 주의 주석을 붙인다(LLM 입력과 숫자 질의 결과는 그대로).

온라인 데모(Phase 11): 진입 파일 `streamlit_app.py`가 `DEMO_MODE`를 켜고 `src/jobbrief/ui/app.py`를 `runpy`로 실행한다. 데모 모드는 `data/demo/`의 저장된 가상 예시만 읽고 외부 클라이언트를 만들지 않는다(자세한 조건은 `data/demo/README.md`). Streamlit Community Cloud(<https://jobbrief-demo.streamlit.app/>)에 배포했고, `.streamlit/config.toml`의 `server.address = "localhost"`를 그대로 둔 채 첫 배포에서 앱이 정상 동작했다(2026-12-21, 사용자가 화면 확인). Cloud 문서에는 이 설정을 덮어쓰는지 나와 있지 않았으므로 실제로 확인한 사실로 기록한다.

재무 질의 화면(Phase 12): 1면 첫 단(경제면) 바로 아래에 `ui/finance_qa.py`가 "숫자로 물어보기"를 그린다. 분석이 끝난 뒤(브리프가 있고 실행 중이 아닐 때)에만 나온다. 실행 모드는 질문마다 실제 DB의 허용 표를 메모리 DB로 복사한 뒤(`build_sandbox`) `ask_finance`로 답하고 복사본은 바로 닫는다. 결과는 한 줄 답, 표, 접힌 "실행한 SQL", 출처 문구 순이며 거절·실패는 이유만 보인다. 데모 모드는 입력칸을 비활성화하고 `data/demo/finance_qa.json`의 저장된 예시를 버튼으로만 보여 주며, LLM 클라이언트와 DB를 만들지 않는다(테스트로 확인). 데모 예시 파일은 `scripts/make_demo_finance_qa.py`가 만들고, `demo_data.validate_demo_dir`이 스키마·저장된 SQL의 안전 검증·문장 속 숫자의 표 근거·거절 예시 유무·고아 파일을 검사한다.

신문 컨셉 구현: 공통 테마·탭 모양은 `ui/theme.py`(CSS), 제호는 `ui/masthead.py`(1면은 큰 제호, 2·3면은 작은 제호), "가상 공고 · 예시 화면" 표시는 설정 `DEMO_LABEL`(기본 꺼짐)이다. CSS 대상은 `st.container(key=...)`가 만드는 `st-key-*` 클래스와 Streamlit의 `data-testid`에 기대므로 Streamlit 버전을 올리면 화면을 다시 확인한다. theme.py 수정은 서버를 다시 띄워야 반영된다.

각주: 화면과 마크다운이 같은 번호를 쓰도록 근거 ID·출처 제목을 각주로 바꾸는 코드를 `graph/footnotes.py`에 모았다(2면 번호는 `documents/notes.py`, 1면·공용 HTML은 `ui/page_notes.py`). 번호는 LLM이 아니라 코드가 붙이고, 출처를 찾지 못한 연결 포인트는 화면과 마크다운에서 뺀다.

표시 단계 처리(저장한 JSON은 바꾸지 않는다): LLM 문장에 남은 경험 ID(`exp-02`)는 `graph/experience_names.py`가 화면·마크다운을 그릴 때 「경험 제목」으로 바꾸고 조사를 맞춘다(지운 경험은 "삭제된 경험"). 인용 원문 발췌(`ui/components.py`의 `excerpt`)는 표 조각 줄을 빼고 낱말 단위로 자르며, 마크다운으로 그리는 문장의 `~`는 취소선이 되지 않게 이스케이프한다(`md_safe`). 화면의 출처 목록에는 청크 번호를 적지 않는다.

접근성: 색에만 기대지 않는다(갭은 눈금+글자, 상자는 글자 라벨+테두리 굵기, 이모지 없음). 상자는 `ui/notice.py` 하나에서 그리며 오류·주의는 `role="alert"`, 안내·완료와 글자 수 초과 여부는 `role="status"`다. 장식용 눈금·막대는 `aria-hidden`, 문항·분류 라디오 버튼은 `:focus-visible` 테두리를 둔다. 실제 스크린리더와 색 대비는 확인하지 않았다.

UI 실행 구조: 그래프는 백그라운드 스레드에서 `start_brief`/`resume_brief`(brief_graph.py)로 돌고, 노드 이벤트(`on_event`)는 큐에만 넣는다(병렬 노드가 다른 스레드에서 호출하므로). 메인 스크립트가 큐를 비우며 `st.status`와 섹션 자리를 갱신한다. 회사 후보 interrupt는 같은 `thread_id`로 `Command(resume)`을 다시 호출해 재개한다(그래프·체크포인터는 실행별로 `st.session_state`에 보관).
```
