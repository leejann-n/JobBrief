# JobBrief

> 공고 맞춤 AI 취업 준비 에이전트
> 채용 공고 하나로 기업 분석, 이력서 갭 분석, 자소서·면접 준비까지

**JobBrief**는 채용 공고와 내 이력서를 입력하면 그 회사·직무에 맞춘 **지원 준비 패키지(브리프)** 를 만들어 주는 AI 에이전트입니다.

## 무엇을 해주나요

| 단계 | 기능 |
|---|---|
| **분석** | 회사 한눈에 보기(기업개황·최근 3년 실적) · 요즘 이 회사는(최근 공시·뉴스) · 리스크와 사업 방향(사업보고서 RAG) · 공고 요구 역량 · 내 경험과의 갭 |
| **서류 준비** | 자소서 문항 해석 · 경험 소재 추천 · 문단 구조 설계 · 첨삭 피드백 |
| **면접 준비** | 회사 이슈·자소서 기반 예상 질문 · 답변 피드백 · (2차) 모의 면접 |

JobBrief는 자소서를 대신 써주지 않습니다. 더 잘 쓰도록 돕는 도구입니다.

> 결과물 예시: [샘플 브리프(삼성전자, 가상 공고·가상 이력서 기반)](docs/samples/sample_brief_samsung.md)

## 기술적 특징

- **SQL + RAG 하이브리드**: 재무제표는 SQLite에서 안전한 SQL로 조회하고, 사업보고서는 벡터 검색(RAG)으로 근거를 찾습니다.
- **에이전트 오케스트레이션**: LangGraph로 공고 파싱 → 기업 식별 → 병렬 분석(재무/뉴스/리스크) → 갭 분석 → 브리프 조립 흐름을 구성합니다.
- **근거 인용**: 모든 리스크·뉴스 항목에 사업보고서 섹션, 공시 번호, 기사 링크를 붙입니다.
- **정량 평가**: 재무 수치 정확도, RAG 근거 정확도, 공고 파싱 F1, 갭 분석 루브릭 평가를 측정합니다. (`docs/EVALUATION.md`)

## 시작하기

```bash
uv sync
cp .env.example .env        # API 키 입력
uv run python scripts/ingest_dart.py --corp "삼성전자" --years 3
uv run python scripts/build_index.py --corp "삼성전자"
uv run python scripts/news_digest.py --corp "삼성전자" --days 60
uv run python scripts/parse_posting.py --file data/user/postings/공고.txt
uv run python scripts/extract_experiences.py --resume data/user/resume.pdf
uv run python scripts/analyze_gap.py --posting-json data/user/postings/공고.posting.json
uv run python scripts/make_brief.py --posting-json data/user/postings/공고.posting.json
uv run streamlit run src/jobbrief/ui/app.py
```

## 문제 해결

**`uv sync`가 `invalid peer certificate: UnknownIssuer`로 실패할 때** (회사망·보안 프로그램이 TLS 인증서를 바꾸는 환경): OS 인증서 저장소를 사용하도록 실행한다. 인증서 검증을 끄는 옵션이 아니다.

```bash
uv sync --system-certs
```

## 문서

- [PRD](docs/PRD.md): 무엇을, 왜 만드는가
- [아키텍처](docs/ARCHITECTURE.md): 구성 요소와 데이터 흐름
- [데이터 소스](docs/DATA_SOURCES.md): API와 데이터 사용 원칙
- [평가](docs/EVALUATION.md): 품질 측정 방법
- [로드맵](docs/ROADMAP.md): 단계별 진행 상황

## 데이터 출처

- 금융감독원 전자공시시스템 OpenDART API
- 네이버 검색 API(뉴스): 제목·요약·링크만 사용하며 기사 원문은 저장하지 않습니다.
