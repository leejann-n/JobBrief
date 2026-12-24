"""면접 답변 피드백: STAR·점수·개선 포인트·구조 제안·꼬리 질문. 모범 답안은 만들지 않는다.

분량(글자 수·낭독 시간)은 코드가 계산해 프롬프트에 주고, 형식(꼬리 질문 2개, 개선 포인트 4개 이하,
구조 제안이 문장형 답안이 아닌지)은 코드가 점검한다.
"""

from __future__ import annotations

import logging

import anthropic
from pydantic import BaseModel, Field

from jobbrief.analysis.gap import build_company_context
from jobbrief.analysis.news_policy import without_news
from jobbrief.documents.context import experiences_json
from jobbrief.documents.outline import is_sentence_like
from jobbrief.llm.client import LLMClient, LLMOutputError
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.brief import JobBrief, RiskAnalysis
from jobbrief.schemas.documents import Improvement
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import (
    FOLLOW_UP_COUNT,
    AnswerReview,
    AnswerScores,
    AnswerStats,
    InterviewQuestion,
    StarCheck,
)

logger = logging.getLogger(__name__)

REVIEW_MAX_TOKENS = 8192
CHARS_PER_MIN_FAST, CHARS_PER_MIN_SLOW = 350, 300  # 한국어 낭독 속도(분당 글자 수)
TARGET_SECONDS = (60, 90)  # 적정 답변 분량
MAX_IMPROVEMENTS = 4
MAX_STRUCTURE_STEP_CHARS = 80  # 구조 제안은 단계별 한 줄. 이보다 길면 답안 문장으로 본다
SENTENCE_RATIO_LIMIT = 0.5
STRUCTURE_RETRY_NOTE = (
    "\n\n[추가 지시] 직전 응답의 structure_suggestion이 답안 문장처럼 쓰였습니다. "
    "같은 JSON 형식으로 다시 답하되, structure_suggestion의 각 단계는 "
    f"{MAX_STRUCTURE_STEP_CHARS}자 이하의 명사구로 쓰세요."
)


class _Response(BaseModel):
    star: StarCheck | None = None
    scores: AnswerScores
    improvements: list[Improvement] = Field(min_length=2)
    structure_suggestion: list[str] = Field(default_factory=list)
    follow_ups: list[str] = Field(min_length=FOLLOW_UP_COUNT)


def answer_stats(answer: str) -> AnswerStats:
    """답변 글자 수와 예상 낭독 시간(분당 300~350자 기준)."""
    text = answer.replace("\r\n", "\n").strip()
    chars = len(text)
    seconds_min = round(chars / CHARS_PER_MIN_FAST * 60)
    seconds_max = round(chars / CHARS_PER_MIN_SLOW * 60)
    return AnswerStats(
        char_count=chars,
        char_count_no_space=sum(1 for ch in text if not ch.isspace()),
        seconds_min=seconds_min,
        seconds_max=seconds_max,
        in_target_range=seconds_min <= TARGET_SECONDS[1] and seconds_max >= TARGET_SECONDS[0],
    )


def stats_text(stats: AnswerStats) -> str:
    """프롬프트에 넣을 분량 설명."""
    lo, hi = TARGET_SECONDS
    verdict = "적정 범위와 겹침" if stats.in_target_range else "적정 범위(60~90초)를 벗어남"
    return (
        f"공백 포함 {stats.char_count}자 / 공백 제외 {stats.char_count_no_space}자, "
        f"예상 낭독 시간 약 {stats.seconds_min}~{stats.seconds_max}초 "
        f"(분당 {CHARS_PER_MIN_SLOW}~{CHARS_PER_MIN_FAST}자 기준). "
        f"적정 분량 {lo}~{hi}초 → {verdict}"
    )


def check_structure(steps: list[str]) -> list[str]:
    """구조 제안이 단계별 한 줄 메모가 아니라 답안 문장처럼 보이면 안내 문구를 돌려준다."""
    notes: list[str] = []
    long_steps = [s for s in steps if len(s) > MAX_STRUCTURE_STEP_CHARS]
    if long_steps:
        notes.append(
            f"구조 제안 {len(long_steps)}단계가 {MAX_STRUCTURE_STEP_CHARS}자를 넘습니다. "
            "답안 문장이 아니라 구성 지침으로만 참고하세요."
        )
    sentences = [s for s in steps if is_sentence_like(s)]
    if steps and len(sentences) / len(steps) > SENTENCE_RATIO_LIMIT:
        notes.append("구조 제안이 완결 문장처럼 쓰여 있습니다. 구성 지침으로만 참고하세요.")
    return notes


def _clean_steps(steps: list[str]) -> list[str]:
    return [s.strip() for s in steps if s.strip()]


def _retry_structure(llm: LLMClient, system: str, user: str, first: list[str]) -> list[str]:
    """구조 제안이 걸리면 1회만 다시 요청한다. 구조 제안만 바꾸고, 나아지지 않으면 첫 것을 쓴다."""
    try:
        second = llm.complete_json(
            system, user + STRUCTURE_RETRY_NOTE, _Response, max_tokens=REVIEW_MAX_TOKENS
        )
    except (LLMOutputError, anthropic.APIError):
        logger.warning("구조 제안 재요청에 실패해 첫 응답을 씁니다", exc_info=True)
        return first
    steps = _clean_steps(second.structure_suggestion)
    if steps and len(check_structure(steps)) < len(check_structure(first)):
        return steps
    return first


def review_answer(
    question: InterviewQuestion,
    answer: str,
    brief: JobBrief,
    experiences: list[Experience],
    *,
    llm: LLMClient,
) -> AnswerReview:
    """답변 하나를 피드백한다(LLM 1회). 빈 답변이면 ValueError."""
    if not answer.strip():
        raise ValueError("피드백할 답변이 비어 있습니다")
    stats = answer_stats(answer)
    risk_view = RiskAnalysis(
        risks=brief.risks,
        business_direction=brief.business_direction,
        available=bool(brief.risks or brief.business_direction),
        report_year=brief.report_year,
    )
    context = build_company_context(brief.posting, brief.company, risk_view)
    sources = without_news(question.related.citations)
    if sources:
        context += "\n질문의 근거 출처: " + "; ".join(c.title for c in sources)
    prompt = load_prompt(
        "interview/answer_reviewer.md",
        question=question.question,
        intent=question.intent,
        answer=answer.strip(),
        answer_stats=stats_text(stats),
        experiences_json=experiences_json(experiences),
        company_context=context,
    )
    response = llm.complete_json(
        prompt.system, prompt.user, _Response, max_tokens=REVIEW_MAX_TOKENS
    )
    notes: list[str] = []
    improvements = response.improvements
    if len(improvements) > MAX_IMPROVEMENTS:
        notes.append(f"개선 포인트는 중요도 순 {MAX_IMPROVEMENTS}개까지만 보여줍니다.")
        improvements = improvements[:MAX_IMPROVEMENTS]
    steps = _clean_steps(response.structure_suggestion)
    if check_structure(steps):
        steps = _retry_structure(llm, prompt.system, prompt.user, steps)
    notes += check_structure(steps)
    for note in notes:
        logger.warning("답변 피드백(%s): %s", question.id, note)
    return AnswerReview(
        question_id=question.id,
        star=response.star,
        scores=response.scores,
        improvements=improvements,
        structure_suggestion=steps,
        follow_ups=[f.strip() for f in response.follow_ups[:FOLLOW_UP_COUNT]],
        stats=stats,
        notes=notes,
    )
