# Phase 6 — 서류 준비

브리프와 경험 DB를 바탕으로 자소서 준비를 돕는 기능 네 개를 만들어줘. **CLAUDE.md 6장 3번: 자소서 본문을 대신 써주는 기능은 만들지 않는다.** 프롬프트는 `prompts/documents/`를 사용.

## 할 일

1. **스키마 `schemas/documents.py`**
   - `QuestionInterpretation`: question_id, intent, evaluated_competencies, what_good_answers_show, pitfalls, company_hooks(브리프에서 연결할 수 있는 회사 이슈·키워드)
   - `MaterialPlan`: 문항별 1·2순위 경험 ID와 이유, 경험 중복 사용 경고, 쓸 만한 경험이 없는 문항 표시
   - `Outline`: 문항별 문단 개요(문단 역할, 담을 내용 메모, 권장 분량 비율), 반영할 키워드 — 완성 문장이 아니라 메모 형태
   - `EssayReview`: 루브릭 항목별 점수(1~5)와 근거, 잘된 점, 개선점, 문장 수정 예시(최대 3개, 원문 문장 → 제안 문장 → 이유), 글자 수 확인

2. **`documents/interpret.py`**: `interpret_questions(brief) -> list[QuestionInterpretation]`
   - 공고에 문항이 없으면 사용자가 문항을 직접 입력할 수 있게 함수 인자로 받음

3. **`documents/materials.py`**: `plan_materials(interpretations, experiences, brief) -> MaterialPlan`
   - 같은 경험이 여러 문항의 1순위가 되면 코드에서 감지해 재배분을 요청하거나 경고
   - 경험 ID 유효성 검증

4. **`documents/outline.py`**: `design_outline(question, interpretation, chosen_experiences, brief) -> Outline`
   - 출력이 완성 문장으로 이루어지지 않도록 프롬프트와 후처리로 제한 (예: 각 메모 항목 길이 상한, 문장형 종결어미 비율 검사 후 경고)

5. **`documents/review.py`**: `review_essay(question, draft, char_limit, interpretation, brief) -> EssayReview`
   - 글자 수는 코드로 계산 (공백 포함/제외 둘 다)
   - 문장 수정 예시는 최대 3개로 코드에서 자름
   - 루브릭: 문항 의도 부합, 두괄식/구조, 구체성(수치·행동), 회사·직무 연결, 문장 가독성

6. **`graph/documents_graph.py`**: interpret → materials → outline 흐름 (review는 사용자가 초안을 쓴 뒤 별도 호출)

7. **스크립트**: `scripts/documents.py --brief <id> [--review draft.txt --question q1]`

8. **테스트**: FakeLLM 기반, 중복 배분 감지, ID 검증, 수정 예시 3개 제한, 글자 수 계산

## 완료 조건
- [ ] `uv run pytest -q` 통과
- [ ] Phase 5에서 만든 실제 브리프로 문항 해석·소재 추천·개요 확인
- [ ] 본인 자소서 초안 1개로 첨삭 결과 확인 (피드백이 구체적인지, 본문을 통째로 다시 쓰지 않는지)
- [ ] ROADMAP Phase 6 체크

먼저 계획을 보여주고 승인받은 뒤 구현해줘.
