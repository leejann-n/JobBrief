# Phase 4 — 공고 분석, 경험 DB, 리스크 분석, 갭 분석

분석 모듈 네 개를 만들어줘. 각 모듈은 독립적으로 실행·테스트 가능해야 하고, Phase 5에서 그래프 노드로 연결한다. 프롬프트는 `prompts/analysis/`의 파일을 그대로 사용하되, 개선이 필요하면 수정 제안을 먼저 해줘.

## 할 일

1. **스키마**: `schemas/posting.py`, `schemas/experience.py`, `schemas/brief.py`에 ARCHITECTURE.md 3장의 모델 정의 (`Citation`, `Requirement`, `EssayQuestion`, `PostingAnalysis`, `Experience`, `RiskItem`, `GapItem`)

2. **`analysis/posting.py`: `parse_posting(text) -> PostingAnalysis`**
   - 프롬프트: `prompts/analysis/posting_parser.md`
   - 후처리: 역량명 정규화(공백·대소문자, 간단한 별칭 사전), 중복 제거
   - `evidence_text`가 실제 공고 원문에 포함되는지 코드로 검증하고 포함되지 않으면 경고 로그 (환각 감지)

3. **`analysis/experience.py`**
   - `extract_experiences(resume_text) -> list[Experience]` (프롬프트: `experience_extractor.md`)
   - `load_resume(path)`: .txt/.md/.pdf (pypdf)
   - `ExperienceStore`: `data/user/experiences.json` 읽기/쓰기, id 안정성 유지(재추출 시 기존 id와 제목 유사도로 매칭)
   - 이력서에 없는 내용을 만들지 않았는지 확인하기 쉽도록 각 경험에 `source_excerpt`(원문 일부)를 추가 필드로 둔다

4. **`analysis/risk.py`: `analyze_risks(corp_code, company_name, posting | None) -> (risks, business_direction)`**
   - Phase 2의 `retrieve_risks()`와 사업 방향용 검색("신규 사업", "투자 계획", "연구개발", "성장 전략") 결과를 `chunk_id`와 함께 프롬프트에 전달
   - 프롬프트: `prompts/analysis/risk_analyzer.md`
   - LLM이 고른 `chunk_id`만 Citation으로 변환, 인용 없는 항목 제거
   - 공고가 있으면 `relevance_to_job`(이 리스크가 지원 직무와 어떻게 연결되는지) 채움
   - 사업보고서가 없으면 빈 결과 + `available=False`

5. **`analysis/company.py`: `build_company_snapshot(corp_code | None) -> CompanySnapshot`**
   - Phase 1의 기업개황 + key_metrics
   - 요약 프롬프트: `prompts/analysis/company_snapshot.md`. 숫자는 코드가 만든 표만 근거로 하고, 증감률도 코드에서 미리 계산해서 넘긴다

6. **`analysis/gap.py`: `analyze_gap(posting, experiences, company_context) -> (list[GapItem], fit_summary)`**
   - 프롬프트: `prompts/analysis/gap_analyzer.md`
   - `evidence_experience_ids`가 실제 경험 ID인지 검증
   - 모든 필수 요구 역량이 결과에 빠짐없이 포함되는지 검증하고, 빠진 항목은 1회 재요청

7. **스크립트**
   - `scripts/parse_posting.py --file posting.txt`
   - `scripts/extract_experiences.py --resume data/user/resume.pdf`
   - `scripts/analyze_gap.py --posting posting.txt` (경험 DB 사용)

8. **테스트**: 각 모듈마다 FakeLLM 기반 테스트. 가짜 공고 2개, 가짜 이력서 1개를 `tests/fixtures/`에 작성

## 완료 조건
- [ ] `uv run pytest -q` 통과
- [ ] 실제 공고 3건으로 파싱 결과를 사람이 확인 (필수/우대 구분, 문항 추출)
- [ ] 본인 이력서로 경험 DB 생성 후 내용 검토·수정
- [ ] 갭 분석 결과에 모든 필수 역량이 포함되고 근거 경험 ID가 유효
- [ ] 리스크 항목마다 인용이 1개 이상
- [ ] ROADMAP Phase 4 체크

먼저 계획을 보여줘. 특히 각 모듈의 입력/출력과 LLM 호출 횟수를 표로 정리해줘.
