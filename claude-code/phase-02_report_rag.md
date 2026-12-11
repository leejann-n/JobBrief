# Phase 2 — 사업보고서 RAG

사업보고서 원문을 내려받아 섹션 단위로 파싱하고, 청킹·임베딩해서 ChromaDB에 넣은 뒤, 출처가 붙은 검색 결과를 돌려주는 기능을 만들어줘. LLM 답변 생성은 Phase 4에서 하므로 이번엔 **검색까지만**.

## 할 일

1. **`data/dart/report_fetcher.py`**
   - `find_latest_business_report(corp_code) -> ReportRef | None`
     - `disclosures()`로 정기공시 중 "사업보고서" 찾기 (정정 보고서가 있으면 최신 정정본 우선)
   - `download_report(rcept_no) -> Path` (ZIP 해제 후 메인 문서 경로 반환, 캐시)

2. **`rag/report_parser.py`**
   - DART 공시 XML을 섹션 트리로 파싱: `Section(path: list[str], title, text, tables: list[str])`
   - 먼저 실제 파일 하나를 열어 태그 구조를 확인하고, 그 구조를 주석으로 정리한 뒤 파서를 작성할 것 (추측으로 작성 금지)
   - 표는 "열1 | 열2" 형태 텍스트로 평탄화. 너무 큰 표(예: 50행 초과)는 앞부분만 남기고 생략 표시
   - 목차, 첨부 서류 목록 등 의미 없는 섹션은 제외 규칙으로 걸러냄
   - 섹션 경로 예: `["II. 사업의 내용", "1. 사업의 개요"]`

3. **`rag/chunker.py`**
   - 섹션 경계 우선, 목표 800~1,000자, 겹침 100~150자 (설정값으로)
   - 각 청크 앞에 `[회사명 | 연도 | 섹션 경로]` 헤더를 붙여 임베딩 (검색 품질 향상)
   - `chunk_id = f"{rcept_no}:{섹션 인덱스}:{청크 인덱스}"`

4. **`rag/embedder.py`**
   - `Embedder` 프로토콜, `LocalEmbedder`(sentence-transformers, 기본 bge-m3), `OpenAIEmbedder`
   - 배치 처리, 첫 로드 시간 로그
   - 테스트용 `FakeEmbedder` (해시 기반 결정적 벡터)

5. **`rag/store.py` + `rag/retriever.py`**
   - Chroma 영속 클라이언트, 컬렉션 `business_reports`
   - 메타데이터: `corp_code, corp_name, rcept_no, bsns_year, section_path(문자열), chunk_id`
   - 같은 rcept_no 재색인 시 기존 청크 삭제 후 재적재
   - `retrieve(corp_code, query, k=5, section_filter=None) -> list[RetrievedChunk]`
     - `RetrievedChunk`는 `Citation`으로 변환 가능해야 함 (`to_citation()`)
   - 리스크 검색용 헬퍼 `retrieve_risks(corp_code)`: 여러 쿼리("위험 요인", "시장 위험", "경쟁 심화", "규제", "환율", "원자재", "소송·우발부채")를 돌려 결과를 합치고 중복 제거

6. **`scripts/build_index.py`**
   - `--corp` / `--corp-code`, 최신 사업보고서 찾기 → 다운로드 → 파싱 → 색인
   - 마지막에 섹션 수, 청크 수, 샘플 검색 결과 3개 출력
   - `--query "질문"` 옵션으로 바로 검색해 보기

7. **테스트**
   - `tests/fixtures/dart/report_sample.xml`: 실제 구조를 축약한 작은 샘플
   - 파서(섹션 경로, 표 평탄화, 제외 규칙), 청커(길이, 겹침, ID), FakeEmbedder로 색인→검색 왕복

## 완료 조건
- [ ] `uv run pytest -q` 통과
- [ ] `uv run python scripts/build_index.py --corp "삼성전자" --query "주요 위험 요인"` 실행 시 섹션 경로가 붙은 관련 청크가 나옴
- [ ] 다른 업종 1곳(금융 또는 유통)도 색인 성공
- [ ] 파싱된 섹션 트리를 `data/processed/sections_{rcept_no}.json`으로 덤프해서 사람이 확인 가능
- [ ] ROADMAP Phase 2 체크

먼저 실제 사업보고서 XML 하나를 내려받아 구조를 요약해서 보여주고, 그걸 바탕으로 파서 설계를 제안해줘. 승인 후 구현.
