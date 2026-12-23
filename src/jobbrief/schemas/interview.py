"""면접 준비 스키마: 예상 질문, 답변 피드백, 모의 면접.

모범 답안 전체는 만들지 않는다. 피드백은 개선 포인트와 답변 구조 제안까지만 담는다.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, get_args

from pydantic import BaseModel, Field

from jobbrief.schemas.citation import Citation
from jobbrief.schemas.documents import Improvement, RubricScore

InterviewCategory = Literal["job", "behavioral", "company_issue", "essay_based", "gap_probe"]
CATEGORIES: tuple[str, ...] = get_args(InterviewCategory)
CATEGORY_LABELS: dict[str, str] = {
    "job": "직무",
    "behavioral": "인성",
    "company_issue": "회사 이슈",
    "essay_based": "자소서 기반",
    "gap_probe": "약점 검증",
}
Difficulty = Literal["easy", "medium", "hard"]
DIFFICULTY_LABELS = {"easy": "쉬움", "medium": "보통", "hard": "어려움"}  # 화면·마크다운 공용
FOLLOW_UP_COUNT = 2  # 답변 피드백이 제안하는 꼬리 질문 수


class InterviewRelated(BaseModel):
    """질문의 근거: 경험 ID, 브리프 출처(Citation), 자소서 문항 ID."""

    experience_ids: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    essay_question_ids: list[str] = Field(default_factory=list)


class InterviewQuestion(BaseModel):
    """예상 면접 질문 한 개."""

    id: str
    category: InterviewCategory
    question: str
    intent: str = ""
    good_answer_points: list[str] = Field(default_factory=list)
    related: InterviewRelated = Field(default_factory=InterviewRelated)
    difficulty: Difficulty = "medium"


class QuestionSet(BaseModel):
    """질문 생성 결과. `notes`는 코드가 제거·보정한 내용과 개수 부족 안내."""

    questions: list[InterviewQuestion] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class InterviewResult(BaseModel):
    """질문 생성 그래프의 결과. 실패한 단계는 `errors`에 기록한다."""

    brief_id: str
    set_id: str = ""  # 생성할 때마다 새로 붙는다. 질문 번호는 세트마다 다시 1번부터다
    questions: list[InterviewQuestion] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    errors: dict[str, str] = Field(default_factory=dict)


class StarItem(BaseModel):
    """STAR 한 항목의 충족 여부와 한 줄 코멘트."""

    present: bool
    comment: str = ""


class StarCheck(BaseModel):
    """STAR(상황·과제·행동·결과) 충족 점검."""

    situation: StarItem
    task: StarItem
    action: StarItem
    result: StarItem


class AnswerScores(BaseModel):
    """답변 점수 4항목(1~5점과 근거)."""

    answers_question: RubricScore  # 질문에 직접 답했는가
    specificity: RubricScore  # 구체성
    company_link: RubricScore  # 회사·직무 연결성
    delivery: RubricScore  # 전달력(길이·명료함)


class AnswerStats(BaseModel):
    """답변 분량(코드가 계산). 낭독 시간은 한국어 분당 300~350자 기준."""

    char_count: int  # 공백 포함
    char_count_no_space: int
    seconds_min: int  # 분당 350자로 읽을 때
    seconds_max: int  # 분당 300자로 읽을 때
    in_target_range: bool  # 적정 분량(60~90초)과 겹치는지


class AnswerReview(BaseModel):
    """면접 답변 피드백. 모범 답안은 담지 않는다."""

    question_id: str
    set_id: str = ""  # 답한 질문의 세트. 비어 있으면 옛 세트로 본다
    star: StarCheck | None = None  # 경험형 질문이 아니면 None
    scores: AnswerScores
    improvements: list[Improvement] = Field(default_factory=list)
    structure_suggestion: list[str] = Field(default_factory=list)
    follow_ups: list[str] = Field(default_factory=list)
    stats: AnswerStats
    notes: list[str] = Field(default_factory=list)  # 코드가 조정한 내용 안내


class MockTurn(BaseModel):
    """모의 면접의 한 발화."""

    speaker: Literal["interviewer", "candidate"]
    text: str
    question_id: str
    kind: Literal["question", "follow_up", "answer"]


class MockSummary(BaseModel):
    """모의 면접 종료 후 전체 피드백(답변별 피드백을 코드로 집계)."""

    answered: int
    follow_ups_asked: int
    reviews: list[AnswerReview] = Field(default_factory=list)
    average_scores: dict[str, float] = Field(default_factory=dict)
    weakest_axis: str | None = None
    common_improvements: list[str] = Field(default_factory=list)
    errors: dict[str, str] = Field(default_factory=dict)


class MockRecord(BaseModel):
    """저장되는 모의 면접 한 판: 선택한 질문, 대화 기록, 종료 여부, 종료 후 요약.

    진행 중에도 턴마다 저장해 두면 `MockSession.resume`으로 이어서 할 수 있다.
    """

    brief_id: str
    set_id: str = ""
    question_ids: list[str] = Field(default_factory=list)  # 이 판에서 던질 준비 질문(순서대로)
    turns: list[MockTurn] = Field(default_factory=list)
    finished: bool = False
    summary: MockSummary | None = None
    created_at: datetime = Field(default_factory=datetime.now)
