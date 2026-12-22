"""eval_analysis.analyses: 저장소에 커밋된 결과 파일로 기록된 수치를 다시 만들 수 있는지 확인."""

from __future__ import annotations

import statistics

import pytest

from jobbrief.eval_analysis import analyses as an

pytestmark = pytest.mark.skipif(
    not (an.RESULTS / "2026-12-21_effort_probe.json").exists(), reason="평가 결과 파일 없음"
)


def test_e2_reproduces_recorded_numbers() -> None:
    by = {r.label: r for r in an.e2_by_type()}
    assert (by["전체"].k, by["전체"].n) == (29, 30)
    assert (by["year_compare"].k, by["year_compare"].n) == (5, 6)
    assert round(by["전체"].lo, 3) == 0.833 and round(by["전체"].hi, 3) == 0.994
    assert [(r.k, r.n) for r in an.e2_repeat_accuracy()] == [(29, 30)] * 3
    costs = an.e2_question_costs()
    assert len(costs["cost"]) == 90  # 30문항 x 3회
    assert 1.0 < sum(costs["cost"]) < 1.2  # 기록된 합계 $1.0814


def test_effort_table_matches_log() -> None:
    rows = {r["effort"]: r for r in an.effort_table()}
    assert rows["high"]["seconds"] == pytest.approx(82.6, abs=0.1)
    assert rows["medium"]["cost"] == pytest.approx(0.1436, abs=0.0005)
    assert rows["low"]["cost"] == pytest.approx(0.1455, abs=0.0005)
    assert rows["medium"]["thinking_tokens"] == 0 < rows["high"]["thinking_tokens"]
    dev = an.e2_effort_dev()
    assert dev["high"]["correct"] == dev["medium"]["correct"] == 12.0


def test_call_time_regression_has_positive_slope() -> None:
    reg = an.call_time_regression()
    assert reg["n"] >= 30 and reg["seconds_per_1k_tokens"] > 0 and 0 < reg["r2"] <= 1


def test_ols_exact_line() -> None:
    slope, intercept, r2 = an.ols([1.0, 2.0, 3.0], [3.0, 5.0, 7.0])
    assert (slope, intercept, r2) == pytest.approx((2.0, 1.0, 1.0))


def test_perf_p50_matches_recorded() -> None:
    rows = {r["label"]: r for r in an.perf_summary()}
    assert rows["기준선(12-15)"]["p50"] == pytest.approx(91.7, abs=0.1)
    assert rows["뉴스 제거(12-17)"]["p50"] == pytest.approx(93.05, abs=0.01)
    lo, hi = rows["뉴스 제거(12-17)"]["median_ci"]
    assert lo <= rows["뉴스 제거(12-17)"]["p50"] <= hi
    assert an.node_medians(an.PERF_FILES["기준선(12-15)"])["risk_analysis"] > 30


def test_e4_partial_counts_match_log() -> None:
    got = [(r.k, r.n) for r in an.e4_partial_rates()]
    assert got == [(3, 43), (6, 36), (4, 36), (4, 36), (13, 44)]
    table = {t["label"]: t for t in an.e4_vs_baseline()}
    assert table["effort medium (12-21)"]["p_two_sided"] < 0.05
    assert table["b 출력 축소 (12-16)"]["p_two_sided"] > 0.2  # EVAL_LOG의 p=0.29와 같은 방향
    per = an.e4_by_company()
    assert sum(k for k, _ in per["effort medium (12-21)"].values()) == 13


def test_consistency_reproduces_recorded_value() -> None:
    base = an.consistency_value(an.consistency_strata("2026-12-15_gap_consistency_outputs"))
    new = an.consistency_value(an.consistency_strata("2026-12-16_gap_consistency_outputs_e"))
    assert base == pytest.approx(0.9213, abs=1e-4) and new == pytest.approx(0.9843, abs=1e-4)
    lo, hi = an.stratified_bootstrap_ci(
        an.consistency_strata("2026-12-16_gap_consistency_outputs_e"), b=1000
    )
    assert lo <= new <= hi


def test_judge_means_reproduce_recorded() -> None:
    assert statistics.fmean(an.judge_item_means("2026-12-15_gap_judge")) == pytest.approx(
        4.267, abs=0.001
    )
    assert statistics.fmean(an.judge_item_means("2026-12-16_gap_judge_e")) == pytest.approx(
        4.453, abs=0.001
    )
    counts = an.judge_score_counts("2026-12-16_gap_judge_e")
    assert all(sum(c.values()) == 15 for c in counts.values())


def test_e7_rates() -> None:
    got = {r.label: (r.k, r.n) for r in an.e7_rates()}
    assert got == {"v1 탐지": (7, 7), "v1 오탐": (18, 33), "v2 탐지": (6, 7), "v2 오탐": (0, 33)}
