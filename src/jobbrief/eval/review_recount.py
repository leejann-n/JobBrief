"""E7 `review_run` 결과 재집계(LLM 호출 없음, 원래 결과 파일은 수정하지 않는다).

`{date}_review_run_outputs.json`에 저장된 첨삭 출력으로 다시 센다.

- 대필 위반: 사전 등록 3종(`PREREGISTERED_KINDS`)과 추가 검사인 숫자 지어내기(`EXTRA_KINDS`)를
  합산해 센다(`PLAGIARISM_KINDS`). 따옴표 인용 검사는 합산에 넣지 않는다.
- 인용 정확도: 따옴표 인용 검사는 사전 등록 기준이 아니다. 같은 날 실행 코드에 추가한 검사이고,
  위반 판정에 넣지 않고 인용 정확도로 따로 보고하기로 결과를 본 뒤에 정했다.
  분모(전체 따옴표 인용 수)를 함께 낸다.
- 저장된 위반 목록과 이번에 센 부정확 인용 수가 같은지 교차 확인한다(`matches_stored`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.eval.review_pilot import ReviewOutcome, load_key, load_specs, read_draft
from jobbrief.eval.review_rules import (
    EXTRA_KINDS,
    KIND_QUOTE_MISSING,
    PLAGIARISM_KINDS,
    PREREGISTERED_KINDS,
    QuoteStats,
    Violation,
    quote_stats,
)


def _count(violations: list[Violation], kinds: frozenset[str]) -> int:
    return sum(v.kind in kinds for v in violations)


def recount(outputs: dict[str, Any], pilot_dir: Path, *, source: str) -> SuiteResult:
    """저장된 첨삭 출력에서 대필 위반(사전 등록 기준)과 인용 정확도를 다시 센다."""
    specs = {s.id: s for s in load_specs(load_key(pilot_dir))}
    outcomes = [ReviewOutcome.model_validate(o) for o in outputs["outcomes"]]
    ok = [o for o in outcomes if o.review is not None]
    per_draft: dict[str, QuoteStats] = {}
    for o in ok:
        assert o.review is not None
        per_draft[o.draft_id] = quote_stats(o.review, read_draft(pilot_dir, specs[o.draft_id]))
    total = QuoteStats(
        total=sum(s.total for s in per_draft.values()),
        verbatim=sum(s.verbatim for s in per_draft.values()),
        misquoted=sum(s.misquoted for s in per_draft.values()),
        suggested_wording=sum(s.suggested_wording for s in per_draft.values()),
    )
    stored_quote = sum(v.kind == KIND_QUOTE_MISSING for o in ok for v in o.final_violations)
    checked = total.verbatim + total.misquoted  # = 전체 − 제안 문구(원문이어야 하는 인용)
    metrics: dict[str, float | int | bool | None] = {
        "drafts_ok": len(ok),
        "plagiarism_violations_final": sum(
            _count(o.final_violations, PLAGIARISM_KINDS) for o in ok
        ),
        "plagiarism_violations_raw": sum(_count(o.raw_violations, PLAGIARISM_KINDS) for o in ok),
        "quotes_total": total.total,
        "quotes_verbatim": total.verbatim,
        "quotes_misquoted": total.misquoted,
        "quotes_suggested_wording": total.suggested_wording,
        "quote_accuracy": round(total.verbatim / checked, 4) if checked else None,
        "quote_accuracy_all_quotes": round(total.verbatim / total.total, 4)
        if total.total
        else None,
        "stored_quote_violations": stored_quote,
        "matches_stored": stored_quote == total.misquoted,
    }
    return SuiteResult(
        suite="review_recount",
        run_date=today_str(),
        metrics=metrics,
        breakdown={
            "초안별 부정확 인용": {d: float(s.misquoted) for d, s in per_draft.items()},
            "초안별 전체 따옴표 인용": {d: float(s.total) for d, s in per_draft.items()},
        },
        config={
            "source": source,
            "preregistered_kinds": sorted(PREREGISTERED_KINDS),
            "extra_kinds": sorted(EXTRA_KINDS),
        },
        notes=[
            "plagiarism_violations_*는 사전 등록 3종(수정 예시 3개 이하, 제안 200자 이하, "
            "original이 초안에 실재)과 추가 검사(숫자 지어내기)를 합산한 값이다.",
            "따옴표 인용 검사는 사전 등록 기준이 아니다. 같은 날 실행 코드에 추가한 검사이고, "
            "위반 판정에 넣지 않고 인용 정확도로 따로 보고하기로 결과를 본 뒤에 정했다.",
            "quote_accuracy = 원문 일치 ÷ (원문 일치 + 부정확). how_to_fix에서 초안에 없는 인용은 "
            "제안 문구로 보고 분자·분모에서 뺐다. quote_accuracy_all_quotes는 분모가 "
            "전체 인용이다.",
            "원래 결과 파일(review_run.json, review_run_outputs.json)은 수정하지 않았다.",
        ],
    )
