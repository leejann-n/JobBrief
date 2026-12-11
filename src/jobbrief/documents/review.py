"""첨삭: 루브릭 5개 항목 점수와 피드백. 글자 수 계산과 수정 예시 제한은 코드가 한다."""

from __future__ import annotations

import logging

from pydantic import BaseModel, Field

from jobbrief.analysis.gap import build_company_context
from jobbrief.llm.client import LLMClient
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.brief import JobBrief, RiskAnalysis
from jobbrief.schemas.documents import (
    MAX_REWRITE_EXAMPLES,
    CharCount,
    EssayReview,
    Improvement,
    QuestionInterpretation,
    RewriteExample,
    RubricScores,
)
from jobbrief.schemas.posting import EssayQuestion

logger = logging.getLogger(__name__)

REVIEW_MAX_TOKENS = 8192  # 4096에서는 모델 내부 추론에 밀려 JSON이 잘린 적이 있다
MAX_SUGGESTION_CHARS = 200  # 제안은 '문장 한 개' 수준. 이보다 길면 문단 재작성으로 보고 버린다.


class _Response(BaseModel):
    scores: RubricScores
    strengths: list[str] = Field(default_factory=list)
    improvements: list[Improvement] = Field(default_factory=list)
    rewrite_examples: list[RewriteExample] = Field(default_factory=list)
    missing_info: list[str] = Field(default_factory=list)


def count_chars(draft: str, limit: int | None = None) -> CharCount:
    """글자 수를 센다. 공백 포함은 줄바꿈 포함 전체(앞뒤 공백 제외), 제한 비교는 공백 포함 기준."""
    text = draft.replace("\r\n", "\n").strip()
    with_spaces = len(text)
    without_spaces = sum(1 for ch in text if not ch.isspace())
    over = limit is not None and with_spaces > limit
    return CharCount(
        with_spaces=with_spaces,
        without_spaces=without_spaces,
        limit=limit,
        over_limit=over,
        over_by=with_spaces - limit if over and limit is not None else 0,
    )


def _squash(text: str) -> str:
    return "".join(text.split())


def limit_rewrite_examples(
    examples: list[RewriteExample], draft: str
) -> tuple[list[RewriteExample], list[str]]:
    """수정 예시를 검증하고 3개로 자른다.

    - `original`이 초안에 실제로 있는 문장이 아니면 버린다(공백 차이는 무시).
    - `suggestion`이 한 문장 수준(200자)을 넘으면 문단 재작성으로 보고 버린다.
    - 남은 것이 3개를 넘으면 앞의 3개만 남긴다.
    """
    squashed_draft = _squash(draft)
    kept: list[RewriteExample] = []
    notes: list[str] = []
    for ex in examples:
        if not ex.original.strip() or _squash(ex.original) not in squashed_draft:
            notes.append(f"초안에 없는 원문 문장의 수정 예시를 제거했습니다: {ex.original[:20]}…")
        elif len(ex.suggestion) > MAX_SUGGESTION_CHARS:
            notes.append(f"제안이 너무 길어(문단 재작성) 제거했습니다: {ex.original[:20]}…")
        else:
            kept.append(ex)
    if len(kept) > MAX_REWRITE_EXAMPLES:
        notes.append(f"수정 예시는 최대 {MAX_REWRITE_EXAMPLES}개까지만 보여줍니다.")
        kept = kept[:MAX_REWRITE_EXAMPLES]
    for note in notes:
        logger.warning("%s", note)
    return kept, notes


def review_essay(
    question: EssayQuestion,
    draft: str,
    char_limit: int | None,
    interpretation: QuestionInterpretation,
    brief: JobBrief,
    *,
    llm: LLMClient,
) -> EssayReview:
    """초안을 루브릭으로 첨삭한다(LLM 1회). `char_limit`이 None이면 문항의 제한을 쓴다."""
    if not draft.strip():
        raise ValueError("첨삭할 초안이 비어 있습니다")
    limit = char_limit if char_limit is not None else question.char_limit
    chars = count_chars(draft, limit)
    risk_view = RiskAnalysis(
        risks=brief.risks,
        business_direction=brief.business_direction,
        available=bool(brief.risks or brief.business_direction),
        report_year=brief.report_year,
    )
    prompt = load_prompt(
        "documents/essay_reviewer.md",
        question_text=question.text,
        char_count=f"공백 포함 {chars.with_spaces}자 / 공백 제외 {chars.without_spaces}자",
        char_limit=f"{limit}자" if limit else "제한 없음",
        interpretation_json=interpretation.model_dump_json(),
        company_context=build_company_context(brief.posting, brief.company, risk_view),
        draft=draft.strip(),
    )
    response = llm.complete_json(
        prompt.system, prompt.user, _Response, max_tokens=REVIEW_MAX_TOKENS
    )
    examples, notes = limit_rewrite_examples(response.rewrite_examples, draft)
    if chars.over_limit:
        notes.append(
            f"글자 수가 제한을 {chars.over_by}자 초과했습니다 "
            f"(공백 포함 {chars.with_spaces}/{limit})."
        )
    return EssayReview(
        question_id=question.id,
        scores=response.scores,
        strengths=response.strengths,
        improvements=response.improvements,
        rewrite_examples=examples,
        missing_info=response.missing_info,
        char_count=chars,
        notes=notes,
    )
