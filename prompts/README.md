# prompts/ — 런타임 LLM 프롬프트

JobBrief가 실행 중에 LLM에 보내는 프롬프트 모음이다. 코드에 프롬프트를 하드코딩하지 않고 여기서 로드한다.

## 형식

```markdown
---
name: posting_parser
version: 1
description: 채용 공고 텍스트를 구조화
---
# System
(시스템 프롬프트)

# User
(사용자 프롬프트, {{변수}} 사용)
```

- 로더(`llm/prompt_loader.py`)는 `# System`과 `# User` 블록을 나눠 반환한다.
- `shared/guardrails.md`는 모든 시스템 프롬프트 앞에 자동으로 붙는다.
- 출력 JSON 스키마는 프롬프트에 예시로 적되, 최종 검증은 Pydantic 모델이 한다. 스키마를 바꾸면 프롬프트와 모델을 함께 고칠 것.
- 프롬프트를 고치면 `version`을 올리고, 평가 결과가 바뀌면 `docs/EVAL_LOG.md`에 기록한다.

## 목록

| 파일 | 사용 모듈 | 출력 |
|---|---|---|
| shared/guardrails.md | 전체 | (공통 규칙) |
| analysis/posting_parser.md | analysis/posting.py | PostingAnalysis |
| analysis/experience_extractor.md | analysis/experience.py | list[Experience] |
| analysis/company_snapshot.md | analysis/company.py | 회사 요약 문단 |
| analysis/news_digest.md | analysis/news.py | list[NewsTopic] (item_id 인용) |
| analysis/risk_analyzer.md | analysis/risk.py | risks, business_direction (chunk_id 인용) |
| analysis/gap_analyzer.md | analysis/gap.py | list[GapItem], fit_summary |
| documents/question_interpreter.md | documents/interpret.py | list[QuestionInterpretation] |
| documents/material_matcher.md | documents/materials.py | MaterialPlan |
| documents/outline_designer.md | documents/outline.py | Outline |
| documents/essay_reviewer.md | documents/review.py | EssayReview |
| interview/question_generator.md | interview/questions.py | list[InterviewQuestion] |
| interview/answer_reviewer.md | interview/review.py | AnswerReview |
| interview/mock_interviewer.md | interview/mock.py | 다음 발화 (P2) |
