"""문단 개요 설계: 문항마다 문단별 설계도(메모)만 만든다. 완성 문장은 만들지 않는다."""

from __future__ import annotations

import logging
import re

from pydantic import BaseModel, Field

from jobbrief.documents.context import experiences_json, hooks_text
from jobbrief.llm.client import LLMClient
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.documents import Outline, OutlineParagraph, QuestionInterpretation
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.posting import EssayQuestion

logger = logging.getLogger(__name__)

# 프롬프트는 메모를 40자 이내로 요구한다. 코드는 약간의 여유(50자)를 두고 경고한다.
MAX_MEMO_CHARS = 50
SENTENCE_RATIO_LIMIT = 0.3  # 문장형 종결 메모가 이 비율을 넘으면 경고
OUTLINE_MAX_TOKENS = 8192
_SENTENCE_END_RE = re.compile(
    r"(습니다|ㅂ니다|입니다|했다|였다|했어요|이다|한다|된다|있다|없다|[.!?])$"
)


class _Response(BaseModel):
    paragraphs: list[OutlineParagraph]
    keywords_to_include: list[str] = Field(default_factory=list)
    opening_tip: str = ""


def is_sentence_like(memo: str) -> bool:
    """메모가 '~했습니다/~이다' 같은 완결 문장 종결로 끝나는지."""
    return bool(_SENTENCE_END_RE.search(memo.strip()))


def normalize_ratios(paragraphs: list[OutlineParagraph]) -> list[OutlineParagraph]:
    """문단 비율의 합을 100으로 맞춘다. 합이 0이면 균등 배분, 오차는 가장 큰 문단에 더한다."""
    if not paragraphs:
        return paragraphs
    total = sum(p.ratio for p in paragraphs)
    if total == 100:
        return paragraphs
    n = len(paragraphs)
    ratios = [round(p.ratio * 100 / total) for p in paragraphs] if total else [100 // n] * n
    ratios[ratios.index(max(ratios))] += 100 - sum(ratios)
    return [p.model_copy(update={"ratio": r}) for p, r in zip(paragraphs, ratios, strict=True)]


def check_outline_format(paragraphs: list[OutlineParagraph]) -> list[str]:
    """완성 문장 여부를 점검한다: 긴 메모, 문장형 종결 비율. 문제가 있으면 경고 문구를 돌려준다."""
    memos = [m for p in paragraphs for m in p.memo]
    warnings: list[str] = []
    long_memos = [m for m in memos if len(m) > MAX_MEMO_CHARS]
    if long_memos:
        warnings.append(
            f"메모 {len(long_memos)}개가 {MAX_MEMO_CHARS}자를 넘습니다"
            "(문장이 아니라 짧은 메모여야 합니다): "
            + " / ".join(m[:20] + "…" for m in long_memos[:3])
        )
    sentence_like = [m for m in memos if is_sentence_like(m)]
    if memos and len(sentence_like) / len(memos) > SENTENCE_RATIO_LIMIT:
        warnings.append(
            f"메모 {len(memos)}개 중 {len(sentence_like)}개가 완결 문장처럼 끝납니다. "
            "개요는 '~ 언급', '~ 수치 제시' 같은 지시형 메모여야 합니다."
        )
    return warnings


def design_outline(
    question: EssayQuestion,
    interpretation: QuestionInterpretation,
    chosen_experiences: list[Experience],
    brief: JobBrief,
    *,
    llm: LLMClient,
) -> Outline:
    """문항 하나의 문단 개요를 설계한다(LLM 1회).

    형식 문제(긴 메모, 문장형 종결 비율)는 거절하지 않고 `Outline.warnings`에 남긴다.
    """
    prompt = load_prompt(
        "documents/outline_designer.md",
        question_id=question.id,
        question_text=question.text,
        char_limit=f"{question.char_limit}자" if question.char_limit else "제한 없음",
        interpretation_json=interpretation.model_dump_json(),
        experiences_json=experiences_json(chosen_experiences),
        company_hooks=hooks_text(interpretation),
    )
    response = llm.complete_json(
        prompt.system, prompt.user, _Response, max_tokens=OUTLINE_MAX_TOKENS
    )
    if not response.paragraphs:
        raise ValueError(f"문항 {question.id}: 개요에 문단이 없습니다")
    warnings = check_outline_format(response.paragraphs)
    for w in warnings:
        logger.warning("개요 형식 경고(%s): %s", question.id, w)
    return Outline(
        question_id=question.id,
        paragraphs=normalize_ratios(response.paragraphs),
        keywords_to_include=[k.strip() for k in response.keywords_to_include if k.strip()],
        opening_tip=response.opening_tip.strip(),
        warnings=warnings,
    )
