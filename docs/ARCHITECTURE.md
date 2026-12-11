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
     └── data/news  ──► 네이버 뉴스 API (실시간, 메타데이터만)
```

### 데이터 성격에 따른 처리 방식

| 데이터 | 성격 | 처리 | 이유 |
|---|---|---|---|
| 재무제표 | 정형, 정확한 숫자 | 사전 적재 → SQL 조회 | 숫자는 LLM이 아니라 DB가 답해야 정확함 |
| 사업보고서 | 비정형 장문, 연 1회 갱신 | 사전 색인 → 벡터 검색(RAG) | 길고 잘 안 바뀜 |
| 공시 목록 | 반정형, 수시 갱신 | 요청 시 API 조회 (캐시 1일) | 최신성 |
| 뉴스 | 비정형, 매일 갱신, 저작권 | 요청 시 API 조회, 메타데이터만 | 최신성 + 원문 저장 금지 |
| 공고·이력서 | 사용자 입력 | LLM 구조화 추출 | 형식이 제각각 |

## 2. LangGraph 그래프

### 2.1 brief_graph (분석)

```
parse_posting
     │
resolve_company ──(후보 여러 개)──► interrupt: 사용자 선택
     │
     ├──► company_snapshot   (DART 개황 + 재무 SQL)      ┐
     ├──► news_digest        (공시 목록 + 뉴스)           ├─ 병렬
     └──► risk_analysis      (사업보고서 RAG)             ┘
     │
load_experiences
     │
gap_analysis
     │
assemble_brief  → JobBrief (JSON) → 저장
```

- `resolve_company`에서 DART 매칭 실패 시 `data_availability.dart = False`로 두고 재무·리스크 노드는 "데이터 없음"을 반환한다.
- 회사가 DART에 있지만 아직 적재되지 않았으면 그 자리에서 적재(on-demand ingest)한다. 시간이 걸리므로 UI에 진행 상태를 보여준다.

### 2.2 documents_graph (서류)

```
interpret_questions → match_materials → design_outline → (사용자 작성) → review_essay
```

### 2.3 interview_graph (면접)

```
generate_questions → (사용자 답변) → review_answer → (P2) follow_up_question 루프
```

### 상태(State)

각 그래프는 TypedDict 또는 Pydantic 기반 state를 쓰며, 공통으로 `brief: JobBrief | None`, `experiences: list[Experience]`를 가진다.

## 3. 핵심 스키마 (`src/jobbrief/schemas/`)

```python
class Citation(BaseModel):
    source_type: Literal["business_report", "disclosure", "news"]
    title: str                  # 섹션명 / 공시명 / 기사 제목
    ref: str                    # chunk_id / 접수번호(rcept_no) / URL
    date: str | None = None
    snippet: str | None = None  # 사업보고서 청크 일부(최대 200자). 뉴스는 API description만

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
    id: str
    title: str
    type: Literal["project", "internship", "work", "activity", "education", "award", "other"]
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
    available: bool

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

class GapItem(BaseModel):
    requirement: str
    strength: Literal["strong", "partial", "none"]
    evidence_experience_ids: list[str]
    reasoning: str
    suggestion: str | None      # partial/none일 때 보완 방법

class JobBrief(BaseModel):
    id: str
    created_at: datetime
    posting: PostingAnalysis
    company: CompanySnapshot
    news: list[NewsTopic]
    risks: list[RiskItem]
    business_direction: list[RiskItem]   # 같은 구조 재사용 (title, description, citations)
    gaps: list[GapItem]
    fit_summary: str
    data_availability: dict[str, bool]   # dart, report, news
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
- P1: 자연어 → SQL. 제약: `SELECT`만 허용, 허용 테이블/뷰 화이트리스트, `LIMIT` 강제, sqlglot으로 파싱 검증, 읽기 전용 연결(`mode=ro`)

### ChromaDB

- 컬렉션: `business_reports`
- 메타데이터: `corp_code, rcept_no, bsns_year, section_path, chunk_id`
- 청킹: 섹션 경계 우선, 약 800~1,000자, 겹침 100~150자, 표는 텍스트로 평탄화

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
├── schemas/    posting.py, experience.py, company.py, news.py, brief.py, documents.py, interview.py
├── data/dart/  client.py, corp_codes.py, ingest.py, report_fetcher.py
├── data/news/  client.py, cleaner.py
├── db/         schema.sql, connection.py, metrics.py, safe_sql.py
├── rag/        report_parser.py, chunker.py, embedder.py, store.py, retriever.py
├── analysis/   posting.py, experience.py, company.py, news.py, risk.py, gap.py
├── documents/  interpret.py, materials.py, outline.py, review.py
├── interview/  questions.py, review.py, mock.py
├── graph/      brief_graph.py, documents_graph.py, interview_graph.py, state.py
└── ui/         app.py, pages/ (분석, 서류, 면접), components.py
```
