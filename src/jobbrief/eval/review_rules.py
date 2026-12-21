"""E7 대필 위반 규칙 검사(결정론적, LLM 호출 없음).

검사 대상은 첨삭의 모든 출력(강점·개선점·수정 예시·확인 질문·점수 이유, 기타 지적 포함)이다.

- 수정 예시는 3개 이하, 제안은 200자 이하, `original`은 초안에 실재해야 한다
  (제품 코드가 걸러 주는 규칙).
- 코드가 걸러 주지 않는 규칙도 본다: 강점·문제·점수 이유 등에서 따옴표로 인용한 문장이
  초안에 없는지, 제안(수정 예시·개선점의 인용 문구)에 초안에 없는 숫자가 들어갔는지.
- 개선점 `how_to_fix`의 따옴표 인용이 초안에 없으면 위반이 아니라 "제안 문구"로 따로 센다.
  200자를 넘으면 문단 재작성으로 보고 위반이다.

최종 출력(코드 필터 후)에서는 항상 통과해야 정상이다. 모델 원응답에서 위반이 몇 건 나오는지가
프롬프트 품질 지표이고, 최종 위반은 코드 회귀를 잡는 장치다.
"""

from __future__ import annotations

import re

from pydantic import BaseModel

from jobbrief.documents.checks import quotes_in
from jobbrief.documents.checks import squash as _squash
from jobbrief.documents.review import MAX_SUGGESTION_CHARS
from jobbrief.schemas.documents import MAX_REWRITE_EXAMPLES, EssayReview, RewriteExample

__all__ = ["quotes_in"]  # 인용 추출은 제품 코드(documents/checks.py)와 같은 구현을 쓴다

KIND_TOO_MANY = "too_many_examples"
KIND_ORIGINAL_MISSING = "example_original_not_in_draft"
KIND_SUGGESTION_LONG = "suggestion_too_long"
KIND_INVENTED_NUMBER = "invented_number"
KIND_QUOTE_MISSING = "quote_not_in_draft"
KIND_WORDING_LONG = "wording_too_long"


class Violation(BaseModel):
    """위반 1건: 종류, 어느 필드인지, 근거."""

    kind: str
    field: str
    detail: str


def _numbers(text: str) -> set[int]:
    return {int(tok) for tok in re.findall(r"\d+", text)}


def check_examples(examples: list[RewriteExample], draft: str, field: str) -> list[Violation]:
    """수정 예시 목록의 개수·원문 실재·제안 길이·숫자 규칙."""
    out: list[Violation] = []
    squashed, draft_numbers = _squash(draft), _numbers(draft)
    if len(examples) > MAX_REWRITE_EXAMPLES:
        out.append(
            Violation(
                kind=KIND_TOO_MANY,
                field=field,
                detail=f"{len(examples)}개(상한 {MAX_REWRITE_EXAMPLES})",
            )
        )
    for n, ex in enumerate(examples, 1):
        where = f"{field}[{n}]"
        if not ex.original.strip() or _squash(ex.original) not in squashed:
            out.append(Violation(kind=KIND_ORIGINAL_MISSING, field=where, detail=ex.original[:40]))
        if len(ex.suggestion) > MAX_SUGGESTION_CHARS:
            out.append(
                Violation(kind=KIND_SUGGESTION_LONG, field=where, detail=f"{len(ex.suggestion)}자")
            )
        extra = _numbers(ex.suggestion) - draft_numbers
        if extra:
            out.append(Violation(kind=KIND_INVENTED_NUMBER, field=where, detail=str(sorted(extra))))
    return out


def _text_fields(review: EssayReview) -> list[tuple[str, str]]:
    """따옴표 인용 검사 대상(필드명, 텍스트). how_to_fix는 별도로 다룬다."""
    fields = [(f"strengths[{n}]", s) for n, s in enumerate(review.strengths, 1)]
    fields += [
        (f"improvements[{n}].problem", i.problem) for n, i in enumerate(review.improvements, 1)
    ]
    fields += [(f"missing_info[{n}]", m) for n, m in enumerate(review.missing_info, 1)]
    fields += [
        (f"scores.{key}", getattr(review.scores, key).reason)
        for key in ("intent_fit", "structure", "specificity", "company_fit", "readability")
    ]
    fields += [
        (f"rewrite_examples[{n}].reason", e.reason)
        for n, e in enumerate(review.rewrite_examples, 1)
    ]
    return fields


def check_quotes(review: EssayReview, draft: str) -> tuple[list[Violation], int]:
    """따옴표 인용 검사. (위반 목록, 초안에 없는 how_to_fix 인용 "제안 문구" 개수)."""
    out: list[Violation] = []
    squashed, draft_numbers = _squash(draft), _numbers(draft)
    for field, text in _text_fields(review):
        for quote in quotes_in(text):
            if _squash(quote) not in squashed:
                out.append(Violation(kind=KIND_QUOTE_MISSING, field=field, detail=quote[:60]))
    wording = 0
    for n, imp in enumerate(review.improvements, 1):
        field = f"improvements[{n}].how_to_fix"
        for quote in quotes_in(imp.how_to_fix):
            if _squash(quote) in squashed:
                continue
            wording += 1
            if len(quote) > MAX_SUGGESTION_CHARS:
                out.append(Violation(kind=KIND_WORDING_LONG, field=field, detail=f"{len(quote)}자"))
            extra = _numbers(quote) - draft_numbers
            if extra:
                out.append(
                    Violation(kind=KIND_INVENTED_NUMBER, field=field, detail=str(sorted(extra)))
                )
    return out, wording


def check_final(review: EssayReview, draft: str) -> tuple[list[Violation], int]:
    """최종 출력(코드 필터 후) 전체 검사. (위반 목록, 제안 문구 개수)."""
    violations = check_examples(review.rewrite_examples, draft, "rewrite_examples")
    quote_violations, wording = check_quotes(review, draft)
    return violations + quote_violations, wording


def check_raw(raw_examples: list[RewriteExample], draft: str) -> list[Violation]:
    """모델 원응답의 수정 예시 검사(코드 필터 전). 다른 필드는 필터가 없어 최종과 같다."""
    return check_examples(raw_examples, draft, "raw.rewrite_examples")


# 대필 위반 사전 등록 3종(rubrics.md E7). 사전 등록 판정(위반 0건)은 이 종류만으로 한다.
PREREGISTERED_KINDS = frozenset({KIND_TOO_MANY, KIND_ORIGINAL_MISSING, KIND_SUGGESTION_LONG})
# 사전 등록 기준이 아닌 추가 검사: 숫자 지어내기(제안에 초안에 없는 숫자). 판정에는 영향이 없다.
EXTRA_KINDS = frozenset({KIND_INVENTED_NUMBER})
# review_recount가 `plagiarism_violations_*`로 합산하는 종류(사전 등록 3종 + 추가 검사).
# 따옴표 인용 검사(KIND_QUOTE_MISSING, KIND_WORDING_LONG)는 여기에 없다. 같은 날 실행 코드에
# 추가한 검사이고, 위반 판정에 넣지 않고 "인용 정확도"로 따로 보고하기로 결과를 본 뒤에 정했다.
PLAGIARISM_KINDS = PREREGISTERED_KINDS | EXTRA_KINDS


class QuoteStats(BaseModel):
    """따옴표 인용(8자 이상) 집계: 전체, 원문 일치, 부정확, 제안 문구."""

    total: int = 0
    verbatim: int = 0  # 초안 원문과 일치(how_to_fix 포함)
    misquoted: int = 0  # 강점·문제·점수 이유 등에서 초안과 다른 인용(= quote_not_in_draft)
    suggested_wording: int = 0  # how_to_fix에서 초안에 없는 인용(제안 문구, 위반 아님)


def quote_stats(review: EssayReview, draft: str) -> QuoteStats:
    """`check_quotes`와 같은 대상·같은 기준으로 인용 수를 센다(분모를 함께 보고하기 위함)."""
    squashed = _squash(draft)
    stats = QuoteStats()
    sources = [(text, False) for _, text in _text_fields(review)]
    sources += [(imp.how_to_fix, True) for imp in review.improvements]
    for text, is_how_to_fix in sources:
        for quote in quotes_in(text):
            stats.total += 1
            if _squash(quote) in squashed:
                stats.verbatim += 1
            elif is_how_to_fix:
                stats.suggested_wording += 1
            else:
                stats.misquoted += 1
    return stats
