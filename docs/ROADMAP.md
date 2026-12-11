# 로드맵 — JobBrief

각 Phase에 대응하는 Claude Code 지시 프롬프트는 `claude-code/` 폴더에 있다.
완료하면 체크하고, 실제로 걸린 기간과 메모를 남긴다.

## 1주차: 데이터 기반

### Phase 0. 프로젝트 셋업 (0.5일) — `claude-code/phase-00_setup.md`
- [x] pyproject.toml, 패키지 구조, ruff/pytest 설정
- [x] config.py (pydantic-settings)
- [x] LLM 클라이언트 래퍼 + 프롬프트 로더 + JSON 출력 검증 + FakeLLM
- [x] 스모크 테스트

### Phase 1. DART 수집과 재무 DB (2일) — `claude-code/phase-01_dart_financials.md`
- [x] DART 클라이언트 (캐시, 재시도, 오류코드 처리)
- [x] 고유번호 적재 + 회사명 검색(정확 일치 → 유사도 후보)
- [x] 기업개황, 재무제표 3개년 적재
- [x] key_metrics 계산 (계정 매칭 규칙, 금융업 처리)
- [x] `scripts/ingest_dart.py`
- [x] 출력 숫자를 DART 원문과 사람이 대조 (삼성전자 2025 연결 일치, `data/eval/financial_golden.csv`에 첫 골든셋 행)

### Phase 2. 사업보고서 RAG (2일) — `claude-code/phase-02_report_rag.md`
- [x] 사업보고서 접수번호 조회 + 원본 다운로드 (정정본 우선, 핵심 섹션이 없으면 원본으로 폴백)
- [x] XML 파싱 → 섹션 트리 (깨진 XML 허용, 소제목 번호 체계 계층)
- [x] 청킹, 임베딩, Chroma 적재 (기본 범위 II·IV·XI)
- [x] 검색 + 인용 객체 반환 (중복 제거, 리스크 쿼리 10개)
- [x] `scripts/build_index.py`
- 메모: 삼성전자·이마트(유통)·신한지주(금융) 색인 확인. 회사 검색 후속 수정(정확 일치 2곳 이상 + 상장사 1곳 자동 선택, 비상장 1곳 + 접두 상장사는 후보 표시) 포함. GPU 임베딩은 보류(`docs/EVALUATION.md` 향후 개선)

## 2주차: 분석 에이전트

### Phase 3. 최근 공시·뉴스 (1일) — `claude-code/phase-03_news_disclosures.md`
- [x] 네이버 뉴스 클라이언트(API HUB) + 정제 + 중복·노이즈 제거
- [x] 최근 공시 목록 (제목 키워드로 우선순위·제외 분류)
- [x] 주제별 요약 (news_digest) — 삼성전자·신한지주 실행 확인(각 6개 주제, 주제당 링크 ≥1)

### Phase 4. 공고·경험·갭 분석 (2일) — `claude-code/phase-04_posting_experience_gap.md`
- [x] 공고 파싱 · 경험 DB · 리스크 분석 · 기업 스냅샷 · 갭 분석 모듈 구현 (가짜 데이터 FakeLLM 테스트 + 실제 LLM 1회 흐름 확인)
- [ ] 실제 공고 3건으로 파싱 결과를 사람이 확인 (필수/우대 구분, 문항 추출)
- [ ] 본인 이력서로 경험 DB 생성 후 내용 검토·수정
- [ ] 실제 데이터로 갭 분석: 모든 필수 역량 포함, 근거 경험 ID 유효
- [ ] 실제 회사 리스크 항목마다 인용 ≥ 1 확인

### Phase 5. 브리프 그래프 (1.5일) — `claude-code/phase-05_brief_graph.md`
- [x] LangGraph brief_graph (병렬 분석, 데이터 없음 처리, 회사 후보 선택, 부분 실패 허용, 노드 완료 이벤트)
- [x] 브리프 저장(JSON)/마크다운 렌더
- [x] `scripts/make_brief.py` CLI로 끝까지 동작 (가짜 공고: 삼성전자 약 60초, 가상식품(비상장) 정상)
- [ ] 실제 공고(상장사) 1건으로 `make_brief.py` 끝까지 성공, 마크다운 확인
- [ ] 실제 비상장사 공고 1건으로 "데이터 없음" 처리 확인
- [ ] 적재된 회사 기준 전체 소요 시간 기록(목표 90초 이내, 실제 공고 3회 이상 평균)
- [x] on-demand 적재·색인 실측(가짜 공고, 현대자동차, 미적재 상태에서 시작): 첫 실행 총 **240.6초**. 회사 데이터 준비 163.9초(재무 적재 약 13초 + 보고서 파싱 약 20초 + **임베딩 129.6초**(136청크, CPU)), 나머지 분석 약 77초. 이미 적재된 회사는 준비 0.2초라 총 약 60~77초(삼성전자 59.6초 / 공고 파싱 포함 추정 약 77초). 준비 시간의 대부분은 CPU 임베딩.

## 3주차: 서류·면접·UI

### Phase 6. 서류 준비 (2일) — `claude-code/phase-06_documents.md`
- [x] 문항 해석, 소재 추천, 구조 설계, 첨삭 (`documents/`, `graph/documents_graph.py`, `scripts/documents.py`)
- [x] 가짜 공고(posting_a)·가짜 이력서·가짜 초안(`tests/fixtures/essays/draft_samsung_q2.txt`)으로 실제 LLM 검증

### Phase 7. 면접 준비 (1.5일) — `claude-code/phase-07_interview.md`
- [x] 예상 질문, 답변 피드백 (`interview/questions.py`, `review.py`, `graph/interview_graph.py`, `scripts/interview.py`)
- [x] (P2) 모의 면접: `interview/mock.py`의 `MockSession`(인터페이스와 최소 구현, 꼬리 질문 최대 2회 상한은 코드가 보장). CLI 대화 루프는 미구현
- [x] 가짜 삼성전자 브리프·가짜 경험 DB·가짜 초안으로 실제 LLM 검증: 질문 15개(카테고리별 3개), 회사 이슈 질문 3개 모두 사업보고서 출처 2개씩 포함, 가짜 답변 2개(`tests/fixtures/answers/`) 피드백 확인
- [ ] 본인 브리프·본인 답변으로 질문 15개 이상 생성, 회사 이슈 출처 링크 확인, 본인 답변 2개 피드백 확인

### Phase 8. Streamlit UI (2일) — `claude-code/phase-08_ui.md`
- [ ] 분석/서류/면접 탭, 진행 상태 표시, 출처 링크, 경험 DB 편집
- [ ] 처음 보는 회사는 "회사 데이터 준비 중" 안내 표시(약 3~4분, 첫 1회만. `prepare_company_data` 노드 이벤트 사용)
- [ ] 섹션이 완성되는 대로 순차 표시(체감 대기시간 단축) — Phase 5 그래프의 노드별 완료 이벤트(`on_event` 콜백 / `stream`)를 사용

## 4주차: 평가와 마무리

### Phase 9. 평가와 포트폴리오 정리 (3~4일) — `claude-code/phase-09_eval_polish.md`
- [ ] 골든셋·질문셋·공고 라벨 구축 (사람 작업 포함)
- [ ] `scripts/run_eval.py`
- [ ] 실패 사례 개선 + EVAL_LOG
- [ ] README 수치, 아키텍처 그림, 데모 GIF/영상

## 이후 (P1/P2)
- [ ] 재무 자연어 질의 (Text-to-SQL, 안전장치)
- [ ] 브리프 PDF 내보내기
- [ ] 모의 면접 꼬리 질문 루프
- [ ] 고용24 직무 트렌드
- [ ] 지원 현황 트래커
- [ ] 배포 (Streamlit Community Cloud 또는 Docker)
