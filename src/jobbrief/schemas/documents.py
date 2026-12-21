"""서류 준비 스키마: 문항 해석, 소재 추천, 문단 개요, 첨삭.

자소서 본문을 대신 쓰지 않는다(CLAUDE.md 6장 3번). 개요는 메모, 첨삭은 피드백과 문장 예시만 담는다.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

MAX_REWRITE_EXAMPLES = 3


class CompanyHook(BaseModel):
    """문항에서 연결할 수 있는 회사 이슈·키워드. 출처는 브리프 안의 항목 제목."""

    hook: str
    source_title: str


class QuestionInterpretation(BaseModel):
    """문항 한 개의 출제 의도 해석."""

    question_id: str
    intent: str
    evaluated_competencies: list[str] = Field(default_factory=list)
    what_good_answers_show: list[str] = Field(default_factory=list)
    pitfalls: list[str] = Field(default_factory=list)
    company_hooks: list[CompanyHook] = Field(default_factory=list)


class MaterialChoice(BaseModel):
    """문항에 추천한 경험 하나와 이유·강조할 측면."""

    experience_id: str
    reason: str
    angle: str = ""


class MaterialAssignment(BaseModel):
    """문항별 1·2순위 경험."""

    question_id: str
    primary: MaterialChoice | None = None
    secondary: MaterialChoice | None = None


class NoFitQuestion(BaseModel):
    """쓸 만한 경험이 없는 문항과, 떠올려볼 경험 유형 질문."""

    question_id: str
    hint: str = ""


class MaterialPlan(BaseModel):
    """문항별 소재 배분 결과."""

    assignments: list[MaterialAssignment] = Field(default_factory=list)
    duplicate_warnings: list[str] = Field(default_factory=list)
    no_fit_questions: list[NoFitQuestion] = Field(default_factory=list)


class OutlineParagraph(BaseModel):
    """문단 한 개의 설계: 역할, 담을 내용 메모(문장 아님), 권장 분량 비율(%)."""

    role: str
    memo: list[str] = Field(default_factory=list)
    ratio: int = Field(ge=0, le=100)


class Outline(BaseModel):
    """문항 한 개의 문단 개요. `warnings`는 코드가 찾은 형식 문제(긴 메모, 문장형 종결 등)."""

    question_id: str
    paragraphs: list[OutlineParagraph] = Field(min_length=1)
    keywords_to_include: list[str] = Field(default_factory=list)
    opening_tip: str = ""
    warnings: list[str] = Field(default_factory=list)


class RubricScore(BaseModel):
    """루브릭 한 항목: 1~5점과 근거."""

    score: int = Field(ge=1, le=5)
    reason: str


class RubricScores(BaseModel):
    """첨삭 루브릭 5개 항목(모두 필수)."""

    intent_fit: RubricScore  # 문항 의도 부합
    structure: RubricScore  # 두괄식/구조
    specificity: RubricScore  # 구체성(수치·행동)
    company_fit: RubricScore  # 회사·직무 연결
    readability: RubricScore  # 문장 가독성


class Improvement(BaseModel):
    """개선점: 무엇이 문제인지와 어떻게 고칠지.

    `severity`: missing = 요소가 초안에 없음(두괄식은 첫 문단에 없음), weak = 있으나 약해 보강 필요.
    예전에 저장된 결과를 읽을 수 있도록 선택값이고, LLM 응답에서는 필수다.
    """

    problem: str
    how_to_fix: str
    severity: Literal["missing", "weak"] | None = None


class RewriteExample(BaseModel):
    """문장 단위 수정 예시: 초안의 원문 문장 → 제안 문장 → 이유."""

    original: str
    suggestion: str
    reason: str


class CharCount(BaseModel):
    """글자 수(코드가 계산). 제한 비교는 공백 포함 기준."""

    with_spaces: int
    without_spaces: int
    limit: int | None = None
    over_limit: bool = False
    over_by: int = 0


class EssayReview(BaseModel):
    """초안 첨삭 결과."""

    question_id: str
    scores: RubricScores
    strengths: list[str] = Field(default_factory=list)
    improvements: list[Improvement] = Field(default_factory=list)
    rewrite_examples: list[RewriteExample] = Field(default_factory=list)
    missing_info: list[str] = Field(default_factory=list)
    char_count: CharCount
    notes: list[str] = Field(default_factory=list)  # 코드가 제거·조정한 내용 안내


class DocumentsResult(BaseModel):
    """문항 해석 → 소재 → 개요 흐름의 결과. 실패한 단계는 `errors`에 기록한다."""

    brief_id: str
    interpretations: list[QuestionInterpretation] = Field(default_factory=list)
    material_plan: MaterialPlan = Field(default_factory=MaterialPlan)
    outlines: list[Outline] = Field(default_factory=list)
    errors: dict[str, str] = Field(default_factory=dict)
