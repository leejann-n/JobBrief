# Phase 1 — DART 수집과 재무 DB

docs/DATA_SOURCES.md 1장과 docs/ARCHITECTURE.md 4장을 읽고, OpenDART에서 기업 정보와 재무제표를 수집해 SQLite에 적재하는 기능을 만들어줘.

## 할 일

1. **`data/dart/client.py`: `DartClient`**
   - httpx 기반, 타임아웃, tenacity 재시도(네트워크 오류·5xx만)
   - DART 응답의 `status` 코드를 해석해서 의미 있는 예외로 변환 (예: 데이터 없음 `013`은 예외가 아니라 빈 결과, 키 오류·한도 초과는 명확한 예외). 코드표는 공식 개발가이드에서 확인해서 상수로 정의
   - 원본 응답을 `data/raw/dart/{endpoint}/{파라미터 해시}.json|zip`에 캐시. `use_cache` 옵션
   - 메서드: `corp_codes()`, `company(corp_code)`, `disclosures(corp_code, bgn_de, end_de, pblntf_ty=None)`, `financial_statements(corp_code, year, reprt_code, fs_div)`, `document(rcept_no)` (document는 Phase 2에서 쓰지만 다운로드 메서드만 여기서 만든다)

2. **`data/dart/corp_codes.py`**
   - corpCode.xml ZIP 해제 → 파싱 → `companies` 테이블에 기본 정보(corp_code, corp_name, corp_name_eng, stock_code) 적재
   - `search_company(name) -> list[CompanyCandidate]`
     - 정확 일치 우선, 그다음 "(주)", "주식회사", 공백 정규화 후 일치, 그다음 rapidfuzz 유사도 상위 5개
     - 상장사(stock_code 있음)를 우선 정렬

3. **`db/schema.sql` + `db/connection.py`**
   - ARCHITECTURE.md의 테이블 생성 (`companies`, `financial_statements`, `disclosures`)
   - 읽기 전용 연결 함수 `connect_readonly()` 분리 (Phase 4 이후의 SQL 도구용)

4. **`data/dart/ingest.py`**
   - `ingest_company(corp_code, years=3)`: 기업개황 갱신 + 최근 N개 사업연도 재무제표 적재
   - 연결(CFS) 우선, 없으면 별도(OFS). 어느 기준인지 기록
   - 최근 사업연도 판단: 현재 날짜 기준으로 사업보고서가 나왔을 가능성이 높은 해부터 시도하고, 없으면 한 해 앞으로
   - 중복 적재 시 upsert

5. **`db/metrics.py`**
   - `get_key_metrics(corp_code, years) -> list[FinancialYear]` (schemas/company.py에 모델 정의)
   - 계정 매칭 규칙을 한 곳에 상수로 정의: 지표별 `account_id` 후보 목록 → `account_nm` 후보 목록 순서
   - 금융업(은행/보험/증권) 대응: 매출액 대신 영업수익 등 대체 계정, 대체했다는 플래그 반환
   - 영업이익률, 부채비율은 코드로 계산 (0으로 나누기, None 처리)

6. **`scripts/ingest_dart.py`** (argparse)
   - `--corp "삼성전자"` 또는 `--corp-code 00126380`, `--years 3`, `--refresh-corp-codes`
   - 후보가 여러 개면 목록을 보여주고 종료(자동 선택 금지)
   - 마지막에 key_metrics 표를 출력

7. **테스트**
   - 실제 API를 부르지 않도록 `tests/fixtures/dart/`에 축약 샘플 응답(JSON, 작은 XML) 작성
   - 회사 검색 정규화, 계정 매칭(일반 제조업 + 금융업 샘플), 비율 계산, upsert, 오류코드 처리
   - 실제 API로 삼성전자 1건 적재하는 integration 테스트 1개

## 완료 조건
- [ ] `uv run pytest -q` 통과
- [ ] `uv run python scripts/ingest_dart.py --corp "삼성전자" --years 3` 실행 시 3개년 매출·영업이익·순이익 출력
- [ ] 금융사 1곳(예: KB금융) 적재 시 대체 계정이 표시되며 오류 없음
- [ ] 출력된 숫자를 DART 원문과 직접 대조해 일치 확인 (사람이 확인, 결과를 PR/커밋 메시지에 기록)
- [ ] ROADMAP Phase 1 체크

먼저 계획을 보여줘. 특히 계정 매칭 규칙 초안(지표별 후보 account_id/account_nm)을 표로 보여주고 승인받은 뒤 구현해줘.
