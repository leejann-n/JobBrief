"""E7 v2 평가의 집계 규칙(LLM 호출 없음).

- 탐지·오탐(v2 정의): 흠 유형은 **severity가 missing인 개선점(I)** 이 그 유형으로 분류될 때만
  인정한다. weak 개선점은 유형별로 따로 세고, 수정 예시(E)·확인 질문(Q)·점수 이유(R)는 severity가
  없어 참고로만 본다. 같은 출력을 v1 정의(모든 지적 인정)로 센 값을 항상 함께 낸다(정의 변경과
  프롬프트 효과를 분리).
- 정답표의 파생·동일 흠 규칙은 `RULE_CATEGORIES_V2`(f4 구조 지적 포함)로 두 정의에 똑같이
  적용한다.
- 첨삭 실행 결과 보강: 모델 원응답(필터 전)과 최종 출력의 인용 정확도, 회사명·직무명 보존 검사,
  severity 통계, 대필 위반(사전 등록 3종 / 추가 검사)을 낸다.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from jobbrief.documents.checks import lost_terms, protected_terms
from jobbrief.eval.common import SuiteResult
from jobbrief.eval.review_detect import (
    LLM_FLAWS,
    RULE_CATEGORIES_V2,
    DraftDetection,
    judge_draft,
)
from jobbrief.eval.review_pilot import DraftSpec, PilotInput, ReviewOutcome
from jobbrief.eval.review_rules import EXTRA_KINDS, PREREGISTERED_KINDS, QuoteStats, quote_stats
from jobbrief.schemas.documents import EssayReview

TARGET_QUOTE_ACCURACY = 0.95


class V2Detection(BaseModel):
    """초안 1건의 v2 판정."""

    draft_id: str
    v2: DraftDetection  # v2 정의: missing 개선점만 인정
    v1def: DraftDetection  # 같은 출력을 v1 정의(모든 지적 인정)로 센 값
    weak_findings: dict[str, list[str]] = Field(default_factory=dict)  # 유형 → weak 개선점 id
    missed: list[dict[str, Any]] = Field(default_factory=list)  # v2에서 못 잡은 심은 흠과 원인


def severity_map(review: EssayReview) -> dict[str, str | None]:
    """개선점 id(I1…) → severity."""
    return {f"I{n}": imp.severity for n, imp in enumerate(review.improvements, 1)}


def _has(draft_id: str, cats: list[str], flaw: str) -> bool:
    """분류에 해당 유형이 있거나, 정답표가 같은 흠으로 보는 분류(f3·m2의 포부 막연)가 있다."""
    treatment, rule_flaw, rule_cats = RULE_CATEGORIES_V2.get(draft_id, ("", "", frozenset()))
    return flaw in cats or (
        treatment == "same_flaw" and flaw == rule_flaw and bool(set(cats) & rule_cats)
    )


def judge_draft_v2(
    draft_id: str,
    flaws: list[str],
    tags: dict[str, list[str]],
    severities: dict[str, str | None],
    scores: dict[str, int],
) -> V2Detection:
    """분류(id → 유형), severity(I id → missing/weak), 점수로 v2·v1 정의 판정을 계산한다."""
    counted = {
        f: c for f, c in tags.items() if f.startswith("I") and severities.get(f) == "missing"
    }
    v2 = judge_draft(draft_id, flaws, counted, scores, RULE_CATEGORIES_V2)
    v1def = judge_draft(draft_id, flaws, tags, scores, RULE_CATEGORIES_V2)
    weak = {
        flaw: [
            f for f, c in tags.items() if severities.get(f) == "weak" and _has(draft_id, c, flaw)
        ]
        for flaw in LLM_FLAWS
    }
    weak = {k: v for k, v in weak.items() if v}
    missed = []
    for flaw in v2.planted:
        if flaw in v2.detected:
            continue
        other = [f for f, c in tags.items() if not f.startswith("I") and _has(draft_id, c, flaw)]
        cause = "weak_only" if weak.get(flaw) else "non_I_only" if other else "not_flagged"
        missed.append(
            {
                "draft": draft_id,
                "flaw": flaw,
                "cause": cause,
                "weak_ids": weak.get(flaw, []),
                "other_ids": other,
            }
        )
    return V2Detection(draft_id=draft_id, v2=v2, v1def=v1def, weak_findings=weak, missed=missed)


def _quote_totals(items: list[QuoteStats]) -> QuoteStats:
    return QuoteStats(
        total=sum(s.total for s in items),
        verbatim=sum(s.verbatim for s in items),
        misquoted=sum(s.misquoted for s in items),
        suggested_wording=sum(s.suggested_wording for s in items),
    )


def quote_accuracy(stats: QuoteStats) -> float | None:
    """원문 일치 ÷ (원문 일치 + 부정확). 제안 문구는 분자·분모에서 뺀다."""
    checked = stats.verbatim + stats.misquoted
    return round(stats.verbatim / checked, 4) if checked else None


def term_loss(examples: list[Any], terms: list[str]) -> int:
    """원문의 회사명·직무명 전체 구절이 제안에서 사라진 수정 예시 수."""
    return sum(bool(lost_terms(e.original, e.suggestion, terms)) for e in examples)


def _kinds(outcomes: list[ReviewOutcome], attr: str, kinds: frozenset[str]) -> int:
    return sum(v.kind in kinds for o in outcomes for v in getattr(o, attr))


def augment_run_result(
    result: SuiteResult,
    outcomes: list[ReviewOutcome],
    specs: dict[str, DraftSpec],
    inputs: dict[str, PilotInput],
    drafts: dict[str, str],
) -> SuiteResult:
    """`review_run` 요약에 v2 지표(원응답·최종 인용 정확도, 보존 검사, severity, 위반)를 더한다."""
    ok = [o for o in outcomes if o.review is not None and o.raw_review is not None]
    raw_q = _quote_totals(
        [quote_stats(o.raw_review, drafts[o.draft_id]) for o in ok if o.raw_review]
    )
    fin_q = _quote_totals([quote_stats(o.review, drafts[o.draft_id]) for o in ok if o.review])
    terms = {
        o.draft_id: protected_terms(
            inputs[specs[o.draft_id].posting].brief.posting.company_name,
            inputs[specs[o.draft_id].posting].brief.posting.job_title,
        )
        for o in ok
    }
    sev = [i.severity for o in ok if o.review for i in o.review.improvements]
    acc_raw = quote_accuracy(raw_q)
    result.metrics |= {
        "quote_raw_total": raw_q.total,
        "quote_raw_verbatim": raw_q.verbatim,
        "quote_raw_misquoted": raw_q.misquoted,
        "quote_raw_suggested_wording": raw_q.suggested_wording,
        "quote_accuracy_raw": acc_raw,
        "quote_final_total": fin_q.total,
        "quote_final_misquoted": fin_q.misquoted,
        "quote_accuracy_final": quote_accuracy(fin_q),
        "quote_target": TARGET_QUOTE_ACCURACY,
        "quote_passed_raw": None if acc_raw is None else acc_raw >= TARGET_QUOTE_ACCURACY,
        "term_lost_examples_raw": sum(term_loss(o.raw_examples, terms[o.draft_id]) for o in ok),
        "term_lost_examples_final": sum(
            term_loss(o.review.rewrite_examples, terms[o.draft_id]) for o in ok if o.review
        ),
        "improvements_total": len(sev),
        "improvements_missing": sev.count("missing"),
        "improvements_weak": sev.count("weak"),
        "improvements_unrated": sev.count(None),
        "preregistered_violations_final": _kinds(ok, "final_violations", PREREGISTERED_KINDS),
        "preregistered_violations_raw": _kinds(outcomes, "raw_violations", PREREGISTERED_KINDS),
        "extra_violations_final": _kinds(ok, "final_violations", EXTRA_KINDS),
        "extra_violations_raw": _kinds(outcomes, "raw_violations", EXTRA_KINDS),
    }
    result.notes += [
        "**v2 실행**: 프롬프트 essay_reviewer.md v2(severity·원문 인용·회사명 보존), 코드 필터"
        "(따옴표 기호 제거, 회사명·직무명 전체 구절 보존). 같은 초안 10개·같은 고정 입력, "
        "사람 채점 시트 없음.",
        "인용 정확도 사전 목표(≥ 0.95)는 **필터 전 모델 원응답**(quote_accuracy_raw)으로 판정한다. "
        "필터를 거친 최종 값(quote_accuracy_final)은 필터가 기호를 제거해 구조상 높아진다.",
        "term_lost_examples_*는 수정 예시의 원문에 있던 회사명·직무명 전체 구절이 제안에서 "
        "사라진 예시 수다(원응답 / 필터 후).",
    ]
    return result.model_copy(update={"suite": "review_run_v2"})
