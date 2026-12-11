# Phase 9 — 평가와 포트폴리오 정리

docs/EVALUATION.md를 구현하고, 결과를 바탕으로 개선한 뒤, 포트폴리오용으로 저장소를 정리해줘.

## 9-1. 평가 프레임워크 (Claude Code)

1. `src/jobbrief/eval/` 패키지
   - `financial.py` (E1): 골든셋 CSV와 `get_key_metrics()` 결과 비교, 지표별·회사별 정확도
   - `retrieval.py` (E3): Recall@k, MRR (정답 섹션 경로 부분 일치 기준)
   - `groundedness.py` (E4): 생성된 리스크 항목마다 인용 청크가 주장을 뒷받침하는지 LLM-judge로 판정 (`prompts/shared/judge_groundedness.md` 새로 작성), 출처 누락률
   - `posting.py` (E5): 요구 역량 P/R/F1, 별칭 사전으로 정규화
   - `rubric.py` (E6, E7): 루브릭 LLM-judge + 사람 점수 CSV 입력 시 상관계수
   - `perf.py` (E8): 브리프 생성 지연(p50/p95), 토큰·비용
2. `scripts/run_eval.py --suite ... | --all`: 콘솔 표 + `data/eval/results/{date}_{suite}.json` + 실패 사례 목록
3. 데이터셋 템플릿 파일과 작성 가이드 (`data/eval/README.md`)

## 9-2. 데이터셋 구축 (사람 작업 + Claude 보조)

- 재무 골든셋은 **사람이 DART 원문에서 직접** 입력 (파이프라인 결과를 정답으로 복사하지 말 것)
- RAG 질문셋 30개: Claude에게 초안을 받고 사람이 사업보고서를 보며 정답 섹션 확인
- 공고 라벨 15건: 사람이 라벨링

## 9-3. 개선 루프

- 각 suite를 돌려 실패 사례를 분류 → 원인별로 하나씩 수정 → 재평가
- `docs/EVAL_LOG.md`에 "문제 → 원인 → 조치 → 전후 수치" 기록

## 9-4. 포트폴리오 정리

- README: 한 줄 소개, 데모 GIF, 아키텍처 그림(mermaid), 핵심 기술 결정 3가지와 이유, 평가 결과 표, 한계와 다음 계획
- `docs/DECISIONS.md`: 주요 설계 결정 기록 (예: 재무는 SQL, 사업보고서는 RAG, 뉴스는 실시간 조회인 이유 / 대필 기능을 넣지 않은 이유 / 인용 ID를 코드에서 검증하는 이유)
- 코드 정리: 죽은 코드 제거, 공개 함수 docstring, 테스트 커버리지 확인
- 데모 시나리오 스크립트: 실제 공고 1건으로 3분 안에 분석 → 서류 → 면접까지 보여주는 순서

## 완료 조건
- [ ] `uv run python scripts/run_eval.py --all` 동작, 결과 파일 생성
- [ ] 목표 수치 달성 또는 미달 원인과 계획이 EVAL_LOG에 기록됨
- [ ] README에 평가 결과 표와 데모 GIF
- [ ] ROADMAP Phase 9 체크

9-1부터 시작해. 먼저 평가 모듈 설계와 데이터셋 파일 형식을 보여주고 승인받은 뒤 구현해줘.
