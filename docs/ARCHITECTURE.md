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
key_summary   (브리프 전체 → "꼭 기억할 3가지", 근거 ID 검증)
     │
assemble_brief  → JobBrief (JSON) → 저장
```

- 실제 노드 순서는 `parse_posting → resolve_company → prepare_company_data → [snapshot·news·risk 병렬] → load_experiences → gap_analysis → key_summary → assemble_brief`이다. `key_summary`는 비핵심 노드라 실패하면 핵심 요약만 비운다.
- 금액 표기는 코드가 정리한다(`analysis/amounts.py`: 백만원 → 억/조 환산). 리스크는 `category`(business/financial)로 사업위험을 앞에 정렬하고, 회사 요약의 "무슨 회사인가"는 사업보고서 II.1 사업의 개요 청크(인용 포함)로 쓴다. on-demand 적재·색인은 `resolve_company`가 아니라 별도 노드 `prepare_company_data`에 둔다(interrupt 재개 시 interrupt가 있던 노드가 처음부터 다시 실행되므로, 느린 작업을 그 안에 두면 반복된다).
- 공고 파싱·브리프 조립만 핵심 노드(실패 시 중단). 나머지는 실패해도 해당 섹션만 비우고 `errors`에 기록한다.
- 노드는 시작/완료/오류 때 `BriefEvent`(`deps.on_event` 콜백)를 낸다. 완료 이벤트의 `update`에 그 섹션의 결과가 실려 UI가 섹션이 끝나는 대로 순차 표시할 수 있다(병렬 노드는 서로 다른 스레드에서 호출하므로 콜백은 스레드 안전해야 함).
- 체크포인터는 개발 중 메모리(`InMemorySaver`)이고 `schemas`의 Pydantic 모델을 msgpack 허용 목록에 등록한다. interrupt 재개는 `thread_id`로 한다.
- `resolve_company`에서 DART 매칭 실패 시 `data_availability.dart = False`로 두고 재무·리스크 노드는 "데이터 없음"을 반환한다.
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

- 그래프는 `generate_questions` 노드 하나(핵심 노드, 실패 시 중단)만 담는다(`run_interview`). `review_answer`는 답변이 생긴 뒤 `scripts/interview.py --answer`(또는 함수 직접 호출)로 따로 부르고, 모의 면접은 `interview/mock.py`의 `MockSession`이 맡는다(CLI 루프는 미구현).
- 코드가 보장하는 것: 질문의 `related`는 브리프에 있는 출처(ref → Citation)·경험 ID·자소서 문항 ID만 허용, 회사 이슈 질문은 인용이 없으면 제거, gap_probe는 갭 분석의 partial/none 역량만 대상(역량당 최대 2개, 없으면 0개), 카테고리별 개수(부족분 1회 재요청·초과분 절단·그래도 모자라면 `notes`), 문자 2-gram 자카드 0.5 이상인 유사 질문 제거.
- 답변 피드백: 분량(글자 수, 분당 300~350자 기준 낭독 시간, 적정 60~90초)은 코드가 계산해 프롬프트(`answer_stats`)에 준다. 꼬리 질문은 정확히 2개, 개선 포인트는 4개까지, 구조 제안이 문장형 답안이면 `notes`에 경고한다. 모범 답안은 만들지 않는다.
- 모의 면접: 다음 준비 질문은 LLM이 바꾸지 않고 그대로 사용, 꼬리 질문 상한(2회)은 LLM 판단과 무관하게 코드가 적용, 종료 후 답변별 피드백을 모아 점수 평균·최약 항목·반복 지적을 집계한다.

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
    news: NewsDigest                     # 주제(NewsTopic) + 실제 커버 기간(news_from~news_to)
    risks: list[RiskItem]
    business_direction: list[RiskItem]   # 같은 구조 재사용 (title, description, citations)
    report_year: int | None              # 리스크·사업 방향 근거 사업보고서 연도
    gaps: list[GapItem]
    fit_summary: str
    data_availability: dict[str, bool]   # dart, report, news, experiences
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
- P1: 자연어 → SQL. 제약: `SELECT`만 허용, 허용 테이블/뷰 화이트리스트, `LIMIT` 강제, sqlglot으로 파싱 검증, 읽기 전용 연결(`mode=ro`)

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
├── data/news/  client.py, cleaner.py
├── db/         schema.sql, connection.py, metrics.py, safe_sql.py
├── rag/        report_parser.py, chunker.py, embedder.py, store.py, retriever.py, dedup.py, indexer.py
├── analysis/   posting.py, experience.py, company.py, news.py, disclosures.py, risk.py, gap.py
├── documents/  interpret.py, materials.py, outline.py, review.py
├── interview/  questions.py, review.py, mock.py
├── graph/      brief_graph.py, deps.py, render.py, state.py, documents_graph.py, interview_graph.py
└── ui/         app.py, pages/ (분석, 서류, 면접), components.py
```
