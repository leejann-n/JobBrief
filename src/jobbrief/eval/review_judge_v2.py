"""E7 v2 judge: 흠 유형 분류(v1과 같은 프롬프트) + 루브릭 5축(v1과 같은 프롬프트) + v2 집계.

LLM judge 프롬프트는 v1과 같다(비교 가능성). 달라지는 것은 집계뿐이다: 흠 유형은 severity가
missing인 개선점만 인정하고(`review_v2.py`), v1 정의로 센 값을 함께 낸다. 분류 judge는 severity를
보지 못한다.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.eval.gap_rubric import NA
from jobbrief.eval.performance import cost_usd
from jobbrief.eval.review_detect import AXIS_FOR_FLAW, LLM_FLAWS, aggregate
from jobbrief.eval.review_judge import (
    TARGET_MEAN,
    ReviewRubricScores,
    _add,
    _snapshot,
    _usage_delta,
    aggregate_rubric,
    judge_rubric,
    tag_review,
)
from jobbrief.eval.review_pilot import ReviewOutcome, load_input, load_key, load_specs, read_draft
from jobbrief.eval.review_sheet import AXIS_LABELS
from jobbrief.eval.review_v2 import V2Detection, judge_draft_v2, severity_map
from jobbrief.llm.client import LLMClient, LLMOutputError

logger = logging.getLogger(__name__)
_SCORE_KEYS = ("intent_fit", "structure", "specificity", "company_fit", "readability")


class JudgedDraftV2(BaseModel):
    """초안 1건의 v2 judge 결과(실패한 호출은 `error`)."""

    draft_id: str
    tags: dict[str, list[str]] = Field(default_factory=dict)
    tag_notes: dict[str, str] = Field(default_factory=dict)
    missing_tag_ids: list[str] = Field(default_factory=list)
    severities: dict[str, str | None] = Field(default_factory=dict)
    scores: ReviewRubricScores | None = None
    detection: V2Detection | None = None
    retry_events: list[dict[str, Any]] = Field(default_factory=list)  # 재시도 사유(분류·루브릭)
    error: str | None = None


def _by_flaw_tables(by_flaw: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
    det = {f: round(c["탐지"] / c["심은 초안"], 3) for f, c in by_flaw.items() if c["심은 초안"]}
    fa = {
        f: round(c["오탐"] / c["흠 없는 초안"], 3) for f, c in by_flaw.items() if c["흠 없는 초안"]
    }
    return {"탐지율": det, "오탐률": fa}


def summarize_v2(
    judged: list[JudgedDraftV2], drafts_n: int, usage: dict[str, dict[str, int]]
) -> SuiteResult:
    """v2 정의 / v1 정의 탐지·오탐, weak 집계, 루브릭, 비용을 요약한다."""
    ok = [j for j in judged if j.detection is not None]
    scored = [j for j in judged if j.scores is not None]
    det_v2 = [j.detection.v2 for j in ok if j.detection]
    det_v1 = [j.detection.v1def for j in ok if j.detection]
    agg2, agg1 = aggregate(det_v2), aggregate(det_v1)
    by2, by1 = agg2.pop("_by_flaw"), agg1.pop("_by_flaw")
    metrics: dict[str, float | int | bool | None] = {
        "drafts": drafts_n,
        "tagged": len(ok),
        "scored": len(scored),
        "judge_errors": sum(j.error is not None for j in judged),
        "judge_retry_events": sum(len(j.retry_events) for j in judged),
    }
    metrics |= agg2  # v2 정의(주 판정)
    metrics |= {
        "v1def_detected_pairs": agg1["detected_pairs"],
        "v1def_detection_rate": agg1["detection_rate"],
        "v1def_false_alarm_pairs": agg1["false_alarm_pairs"],
        "v1def_false_alarm_rate": agg1["false_alarm_rate"],
    }
    sev = [s for j in ok for s in j.severities.values()]
    weak_flaw = sum(
        len(ids) for j in ok if j.detection for ids in j.detection.weak_findings.values()
    )
    missed = [m for j in ok if j.detection for m in j.detection.missed]
    metrics |= {
        "improvements_total": len(sev),
        "improvements_missing": sev.count("missing"),
        "improvements_weak": sev.count("weak"),
        "weak_findings_tagged_as_flaw_type": weak_flaw,
        "planted_missed_v2": len(missed),
        "planted_missed_due_to_weak": sum(m["cause"] == "weak_only" for m in missed),
    }
    rubric = aggregate_rubric([j.scores.values() for j in scored if j.scores])
    metrics |= rubric
    mean_all = rubric["mean_overall"]
    metrics |= {
        "rubric_target": TARGET_MEAN,
        "rubric_passed": None if mean_all is None else mean_all >= TARGET_MEAN,
    }
    parts = [usage["tag"], usage["rubric"]]
    # "all"은 실패·재시도 호출까지 포함한 실제 사용량이라 있으면 그 값으로 비용을 낸다
    total = (
        usage["all"]
        if "all" in usage
        else {k: sum(u.get(k, 0) for u in parts) for k in usage["tag"] | usage["rubric"]}
    )
    metrics["cost_usd"] = round(
        cost_usd(total | {"cache_read_tokens": 0, "cache_creation_tokens": 0}), 4
    )
    metrics["cost_usd_tag"] = round(cost_usd(usage.get("tag", {})), 4)
    metrics["cost_usd_rubric"] = round(cost_usd(usage.get("rubric", {})), 4)
    t2, t1 = _by_flaw_tables(by2), _by_flaw_tables(by1)
    failures: list[dict[str, Any]] = [
        {"draft": j.draft_id, "kind": "judge_error", "detail": j.error} for j in judged if j.error
    ]
    failures += [{"kind": "missed_flaw_v2", **m} for m in missed]
    failures += [
        {"draft": j.draft_id, "kind": "judge_retry", **event}
        for j in judged
        for event in j.retry_events
    ]
    failures += [
        {"draft": d.draft_id, "kind": "type_false_alarm_v2", "flaw": f}
        for d in det_v2
        for f in d.false_alarms
    ]
    failures += [
        {"draft": j.draft_id, "kind": "low_axis", "axis": a, "score": s}
        for j in scored
        if j.scores
        for a, s in j.scores.values().items()
        if s != NA and s <= 3
    ]
    return SuiteResult(
        suite="review_judge_v2",
        run_date=today_str(),
        metrics=metrics,
        breakdown={
            "유형별 탐지율(v2 정의)": t2["탐지율"],
            "유형별 오탐률(v2 정의)": t2["오탐률"],
            "유형별 탐지율(v1 정의로 센 v2)": t1["탐지율"],
            "유형별 오탐률(v1 정의로 센 v2)": t1["오탐률"],
            "초안별 루브릭 평균(5축, NA 제외)": {
                j.draft_id: round(m, 2)
                for j in scored
                if j.scores and (m := j.scores.mean()) is not None
            },
        },
        failures=failures,
        config={
            "axes": AXIS_LABELS,
            "axis_for_flaw": AXIS_FOR_FLAW,
            "llm_flaws": list(LLM_FLAWS),
            "usage": usage,
            "counts_by_flaw_v2": by2,
            "counts_by_flaw_v1def": by1,
            "items": [j.model_dump() for j in judged],
        },
        notes=[
            "**v2 정의**: 흠 유형 탐지·오탐은 severity가 missing인 개선점(I)이 그 유형으로 분류될 "
            "때만 인정한다. weak 개선점은 따로 세고, 수정 예시·확인 질문·점수 이유(E·Q·R)는 "
            "참고로만 본다. `v1def_*`는 같은 출력을 v1 정의(모든 지적 인정)로 센 값이다.",
            "분류·루브릭 judge 프롬프트는 v1과 같고 분류 judge는 severity를 보지 못한다. 정답표 "
            "scoring_rules는 `RULE_CATEGORIES_V2`(f4 구조 지적 포함)로 두 정의에 똑같이 적용했다.",
            "v2의 오탐 정의는 v1 결과를 본 뒤에 바꾼 것이라 v1 0.545와 같은 정의의 비교가 아니다. "
            "같은 초안·정답표를 이미 본 상태라 독립 검증이 아니고, N=1이라 실행 간 변동이 섞여 "
            "있다. judge는 생성과 같은 모델이다. 사람 채점은 v2에서 하지 않았다.",
            "planted_missed_*는 v2 정의에서 못 잡은 심은 흠이다. cause: weak_only = 그 유형을 weak "
            "개선점만 지적, non_I_only = E·Q·R에서만 지적, not_flagged = 아무도 지적하지 않음.",
        ],
    )


def run_review_judge_v2_suite(
    llm: LLMClient,
    outputs: dict[str, Any],
    pilot_dir: Path,
    rubric: str,
    *,
    out_dir: Path | None = None,
) -> SuiteResult:
    """성공한 v2 첨삭마다 분류 1회 + 루브릭 1회. 초안마다 `out_dir`에 중간 결과를 저장한다."""
    specs = {s.id: s for s in load_specs(load_key(pilot_dir))}
    inputs = {k: load_input(pilot_dir, k) for k in {s.posting for s in specs.values()}}
    outcomes = [ReviewOutcome.model_validate(o) for o in outputs["outcomes"]]
    judged: list[JudgedDraftV2] = []
    usage: dict[str, dict[str, int]] = {"tag": {}, "rubric": {}}
    start = _snapshot(llm)
    for o in outcomes:
        if o.review is None:
            continue
        spec = specs[o.draft_id]
        rec = JudgedDraftV2(draft_id=o.draft_id, severities=severity_map(o.review))
        questions = inputs[spec.posting].brief.posting.essay_questions
        question = next(q for q in questions if q.id == spec.question_id)
        retries_before = len(getattr(llm, "retry_events", []))
        try:
            before = _snapshot(llm)
            rec.tags, rec.tag_notes, rec.missing_tag_ids = tag_review(llm, o.review)
            _add(usage["tag"], _usage_delta(llm, before))
            before = _snapshot(llm)
            draft = read_draft(pilot_dir, spec)
            rec.scores = judge_rubric(
                llm, question.text, question.char_limit, draft, o.review, rubric
            )
            _add(usage["rubric"], _usage_delta(llm, before))
            axis_scores = {k: getattr(o.review.scores, k).score for k in _SCORE_KEYS}
            rec.detection = judge_draft_v2(
                o.draft_id, spec.flaws, rec.tags, rec.severities, axis_scores
            )
        except LLMOutputError as exc:
            logger.error("judge 실패: %s (%s)", o.draft_id, exc)
            rec.error = str(exc)[:200]
        rec.retry_events = list(getattr(llm, "retry_events", []))[retries_before:]
        judged.append(rec)
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "review_judge_v2_items.json").write_text(
                json.dumps([j.model_dump() for j in judged], ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    usage["all"] = _usage_delta(llm, start)  # 실패·재시도 호출까지 포함한 실제 사용량
    result = summarize_v2(judged, len(outcomes), usage)
    result.config |= {"rubric": "data/eval/rubrics.md E7", "answer_key_version": 2}
    return result
