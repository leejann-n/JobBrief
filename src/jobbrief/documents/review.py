"""첨삭: 루브릭 5개 항목 점수와 피드백. 글자 수 계산과 수정 예시 제한은 코드가 한다."""

from __future__ import annotations

import logging
from typing import Literal

from pydantic import BaseModel, Field

from jobbrief.analysis.gap import build_company_context
from jobbrief.documents.checks import lost_terms, protected_terms, squash, strip_unverbatim_quotes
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
QUOTE_NOTE_PREFIX = "초안에 없는 문구를 따옴표로 인용한"  # 로그·결과 파일에만 남기는 안내


class _ImprovementOut(Improvement):
    """LLM 응답의 개선점: severity가 필수다(없으면 검증 실패 → 1회 재시도)."""

    severity: Literal["missing", "weak"]


class _Response(BaseModel):
    scores: RubricScores
    strengths: list[str] = Field(default_factory=list)
    improvements: list[_ImprovementOut] = Field(default_factory=list)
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


def limit_rewrite_examples(
    examples: list[RewriteExample], draft: str, protected: list[str] | None = None
) -> tuple[list[RewriteExample], list[str]]:
    """수정 예시를 검증하고 3개로 자른다.

    - `original`이 초안에 실제로 있는 문장이 아니면 버린다(공백 차이는 무시).
    - `suggestion`이 한 문장 수준(200자)을 넘으면 문단 재작성으로 보고 버린다.
    - `protected`(회사명·직무명 전체 구절)가 `original`에 있는데 `suggestion`에서 사라지면 버린다.
    - 남은 것이 3개를 넘으면 앞의 3개만 남긴다.
    """
    squashed_draft = squash(draft)
    kept: list[RewriteExample] = []
    notes: list[str] = []
    for ex in examples:
        lost = lost_terms(ex.original, ex.suggestion, protected or [])
        if not ex.original.strip() or squash(ex.original) not in squashed_draft:
            notes.append(f"초안에 없는 원문 문장의 수정 예시를 제거했습니다: {ex.original[:20]}…")
        elif len(ex.suggestion) > MAX_SUGGESTION_CHARS:
            notes.append(f"제안이 너무 길어(문단 재작성) 제거했습니다: {ex.original[:20]}…")
        elif lost:
            notes.append(f"제안에서 {', '.join(lost)}이(가) 빠져 수정 예시를 제거했습니다.")
        else:
            kept.append(ex)
    if len(kept) > MAX_REWRITE_EXAMPLES:
        notes.append(f"수정 예시는 최대 {MAX_REWRITE_EXAMPLES}개까지만 보여줍니다.")
        kept = kept[:MAX_REWRITE_EXAMPLES]
    for note in notes:
        logger.warning("%s", note)
    return kept, notes


def strip_response_quotes(response: _Response, draft: str) -> tuple[_Response, int]:
    """초안에 없는 문구를 인용한 따옴표 기호를 제거한다(원응답 객체는 바꾸지 않는다).

    대상은 강점·문제·점수 이유·확인 질문·수정 예시 이유이고, `how_to_fix`의 제안 문구는 그대로 둔다.
    """
    removed = 0

    def fix(text: str) -> str:
        nonlocal removed
        new, n = strip_unverbatim_quotes(text, draft)
        removed += n
        return new

    scores = response.scores.model_copy(
        update={
            key: getattr(response.scores, key).model_copy(
                update={"reason": fix(getattr(response.scores, key).reason)}
            )
            for key in RubricScores.model_fields
        }
    )
    cleaned = response.model_copy(
        update={
            "scores": scores,
            "strengths": [fix(s) for s in response.strengths],
            "improvements": [
                i.model_copy(update={"problem": fix(i.problem)}) for i in response.improvements
            ],
            "rewrite_examples": [
                e.model_copy(update={"reason": fix(e.reason)}) for e in response.rewrite_examples
            ],
            "missing_info": [fix(m) for m in response.missing_info],
        }
    )
    return cleaned, removed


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
    terms = protected_terms(brief.posting.company_name, brief.posting.job_title)
    examples, notes = limit_rewrite_examples(response.rewrite_examples, draft, terms)
    response, removed_quotes = strip_response_quotes(
        response.model_copy(update={"rewrite_examples": examples}), draft
    )
    if removed_quotes:
        notes.append(
            f"{QUOTE_NOTE_PREFIX} {removed_quotes}곳의 따옴표를 제거했습니다"
            "(요약·재서술은 인용이 아닙니다)."
        )
        logger.warning("%s", notes[-1])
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
        rewrite_examples=response.rewrite_examples,
        missing_info=response.missing_info,
        char_count=chars,
        notes=notes,
    )
