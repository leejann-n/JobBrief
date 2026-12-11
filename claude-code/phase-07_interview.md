# Phase 7 — 면접 준비

브리프, 경험 DB, (있다면) 사용자가 쓴 자소서를 바탕으로 면접 준비 기능을 만들어줘. 프롬프트는 `prompts/interview/`를 사용.

## 할 일

1. **스키마 `schemas/interview.py`**
   - `InterviewQuestion`: id, category(`job` 직무 / `behavioral` 인성 / `company_issue` 회사 이슈 / `essay_based` 자소서 기반 / `gap_probe` 약점 검증), question, intent, good_answer_points, related(경험 ID / Citation / 자소서 문항 ID), difficulty
   - `AnswerReview`: STAR 항목별 충족 여부, 구체성·회사 연결성·전달력 점수와 근거, 개선 포인트, 예상 꼬리 질문 2개

2. **`interview/questions.py`**: `generate_questions(brief, experiences, essays: dict | None, n_per_category=3)`
   - 회사 이슈 질문은 브리프의 news/risks 인용을 반드시 related에 포함
   - 갭 분석에서 `partial/none`인 역량은 `gap_probe` 질문으로 생성 (면접관이 실제로 찌를 지점)
   - 카테고리별 개수 보장, 중복 질문 제거(유사도)

3. **`interview/review.py`**: `review_answer(question, answer, brief, experiences) -> AnswerReview`
   - 모범 답안 전체를 생성하지 않음. 개선 포인트와 구조 제안까지만

4. **(P2) `interview/mock.py`**: 모의 면접 루프
   - 질문 → 답변 → 꼬리 질문(최대 2회) → 다음 질문. 종료 시 전체 피드백 요약
   - 이번 Phase에서는 인터페이스와 최소 구현만, 시간이 부족하면 건너뛰고 ROADMAP에 표시

5. **`graph/interview_graph.py`** + **`scripts/interview.py --brief <id>`** (CLI에서 질문 목록 출력, `--answer` 옵션으로 피드백)

6. **테스트**: 카테고리별 개수, 회사 이슈 질문의 인용 포함, gap_probe 생성 조건, 중복 제거

## 완료 조건
- [ ] `uv run pytest -q` 통과
- [ ] 실제 브리프로 질문 15개 이상 생성, 회사 이슈 질문에 출처 링크 있음
- [ ] 본인 답변 2개로 피드백 확인
- [ ] ROADMAP Phase 7 체크

먼저 계획을 보여주고 승인받은 뒤 구현해줘.
