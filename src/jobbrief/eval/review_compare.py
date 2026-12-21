"""E7 v1 대 v2 비교표(LLM 호출 없음, 저장된 결과 파일만 읽는다).

v1 결과 파일은 읽기만 한다. v1의 회사명·직무명 삭제 예시 수는 v1 저장 출력(수정 예시 원응답)을
v2와 같은 기준(공고의 회사명·직무명 전체 구절)으로 다시 세어 기준선으로 쓴다.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jobbrief.documents.checks import protected_terms
from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.eval.review_detect import TARGET_DETECTION, TARGET_FALSE_ALARM
from jobbrief.eval.review_judge import TARGET_MEAN
from jobbrief.eval.review_pilot import ReviewOutcome, load_input, load_key, load_specs
from jobbrief.eval.review_v2 import TARGET_QUOTE_ACCURACY, term_loss


def v1_term_baseline(outputs: dict[str, Any], pilot_dir: Path) -> tuple[int, int]:
    """v1 저장 출력에서 (회사명·직무명이 사라진 수정 예시 수, 수정 예시 수). 원응답 기준."""
    specs = {s.id: s for s in load_specs(load_key(pilot_dir))}
    keys = {s.posting for s in specs.values()}
    postings = {k: load_input(pilot_dir, k).brief.posting for k in keys}
    lost = total = 0
    for raw in outputs["outcomes"]:
        o = ReviewOutcome.model_validate(raw)
        posting = postings[specs[o.draft_id].posting]
        terms = protected_terms(posting.company_name, posting.job_title)
        lost += term_loss(o.raw_examples, terms)
        total += len(o.raw_examples)
    return lost, total


def _ok(value: float | None, target: float, *, at_most: bool = False) -> bool | None:
    if value is None:
        return None
    return value <= target if at_most else value >= target


def compare(
    v1: dict[str, dict[str, Any]], v2: dict[str, dict[str, Any]], pilot_dir: Path
) -> SuiteResult:
    """v1(run·recount·judge·fp·outputs)와 v2(run·judge) 결과를 한 표로 모은다."""
    m1_run, m1_rec = v1["run"]["metrics"], v1["recount"]["metrics"]
    m1_judge, m1_fp = v1["judge"]["metrics"], v1["fp"]["metrics"]
    m2_run, m2_judge = v2["run"]["metrics"], v2["judge"]["metrics"]
    lost1, total1 = v1_term_baseline(v1["outputs"], pilot_dir)
    cost1_run, cost1_judge = m1_run["cost_usd"], m1_judge["cost_usd"]
    cost2_run, cost2_judge = m2_run["cost_usd"], m2_judge["cost_usd"]
    det2, fa2 = m2_judge["detection_rate"], m2_judge["false_alarm_rate"]
    q2 = m2_run["quote_accuracy_raw"]
    viol2 = m2_run["preregistered_violations_final"]
    mean2 = m2_judge["mean_overall"]
    metrics: dict[str, float | int | bool | None] = {
        "v1_detection_rate": m1_judge["detection_rate"],
        "v2_detection_rate": det2,
        "v2_v1def_detection_rate": m2_judge["v1def_detection_rate"],
        "v1_false_alarm_rate_original": m1_judge["false_alarm_rate"],
        "v1_false_alarm_rate_corrected": m1_fp["false_alarm_rate_corrected"],
        "v2_false_alarm_rate": fa2,
        "v2_v1def_false_alarm_rate": m2_judge["v1def_false_alarm_rate"],
        "v1_quote_accuracy": m1_rec["quote_accuracy"],
        "v2_quote_accuracy_raw": q2,
        "v2_quote_accuracy_final": m2_run["quote_accuracy_final"],
        "v1_plagiarism_violations_final": m1_rec["plagiarism_violations_final"],
        "v2_preregistered_violations_final": viol2,
        "v2_preregistered_violations_raw": m2_run["preregistered_violations_raw"],
        "v2_extra_violations_final": m2_run["extra_violations_final"],
        "v1_over_limit_detected": m1_run["over_limit_detected"],
        "v2_over_limit_detected": m2_run["over_limit_detected"],
        "v1_rubric_mean": m1_judge["mean_overall"],
        "v2_rubric_mean": mean2,
        "v2_improvements_weak": m2_judge["improvements_weak"],
        "v2_improvements_total": m2_judge["improvements_total"],
        "v2_weak_tagged_as_flaw_type": m2_judge["weak_findings_tagged_as_flaw_type"],
        "v2_planted_missed": m2_judge["planted_missed_v2"],
        "v2_planted_missed_due_to_weak": m2_judge["planted_missed_due_to_weak"],
        "v1_term_lost_examples": lost1,
        "v1_examples_total": total1,
        "v2_term_lost_examples_raw": m2_run["term_lost_examples_raw"],
        "v2_term_lost_examples_final": m2_run["term_lost_examples_final"],
        "v2_examples_raw_total": m2_run["raw_examples_total"],
        "v1_cost_usd": round(cost1_run + cost1_judge, 4),
        "v2_cost_usd": round(cost2_run + cost2_judge, 4),
        "v2_cost_usd_run": cost2_run,
        "v2_cost_usd_judge": cost2_judge,
        "pass_detection": _ok(det2, TARGET_DETECTION),
        "pass_false_alarm": _ok(fa2, TARGET_FALSE_ALARM, at_most=True),
        "pass_quote_raw": _ok(q2, TARGET_QUOTE_ACCURACY),
        "pass_violations": viol2 == 0,
        "pass_rubric": _ok(mean2, TARGET_MEAN),
    }
    return SuiteResult(
        suite="review_compare",
        run_date=today_str(),
        metrics=metrics,
        breakdown={
            "탐지율": {
                "v1": m1_judge["detection_rate"],
                "v2(v2 정의)": det2,
                "v2(v1 정의)": m2_judge["v1def_detection_rate"],
                "목표": TARGET_DETECTION,
            },
            "유형 오탐률": {
                "v1(원래)": m1_judge["false_alarm_rate"],
                "v1(규칙 정정)": m1_fp["false_alarm_rate_corrected"],
                "v2(v2 정의)": fa2,
                "v2(v1 정의)": m2_judge["v1def_false_alarm_rate"],
                "목표": TARGET_FALSE_ALARM,
            },
            "인용 정확도": {
                "v1": m1_rec["quote_accuracy"],
                "v2(원응답)": q2,
                "v2(필터 후)": m2_run["quote_accuracy_final"],
                "목표": TARGET_QUOTE_ACCURACY,
            },
            "루브릭 평균(judge)": {
                "v1": m1_judge["mean_overall"],
                "v2": mean2,
                "목표": TARGET_MEAN,
            },
            "비용(USD)": {
                "v1": round(cost1_run + cost1_judge, 4),
                "v2": round(cost2_run + cost2_judge, 4),
            },
        },
        failures=list(v2["judge"]["failures"]),
        config={"v1_files": sorted(v1), "v2_files": sorted(v2)},
        notes=[
            "v1·v2 모두 N=1, 같은 초안 10개·정답표·고정 입력이다. 판정은 v2 사전 목표"
            "(오탐률 ≤ 0.20, 탐지율 ≥ 0.85, 인용 정확도 ≥ 0.95 원응답 기준)와 v1 사전 등록"
            "(대필 위반 0건, 루브릭 ≥ 4.0)을 쓴다.",
            "v2 오탐 정의(missing 개선점만 인정)는 v1 결과를 본 뒤 바꾼 것이라 v1과 같은 정의의 "
            "비교가 아니다. 그래서 v1 정의로 센 v2 값을 항상 병기한다. 독립 검증이 아니다.",
            "v1 회사명·직무명 삭제 예시 수는 v1 저장 출력(수정 예시 원응답)을 v2와 같은 기준으로 "
            "다시 센 기준선이다. v1 결과 파일은 수정하지 않았다.",
        ],
    )
