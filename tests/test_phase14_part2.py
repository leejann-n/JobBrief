"""Phase 14 2부 판정 계산(R1~R7, D, T): 합성 데이터로 규칙을, 실제 결과로 기록된 값을 확인한다."""

from __future__ import annotations

from pathlib import Path

import pytest

from jobbrief.eval_analysis import analyses as an
from jobbrief.eval_analysis import phase14_part2 as p14

ROOT = Path(__file__).resolve().parents[1]


def _run(partial: int, n: int = 44, *, strict_passed: bool | None = None) -> dict:
    allowed = int(0.07 * n)
    return {
        "run": 1,
        "n": n,
        "supported": n - partial,
        "partial": partial,
        "unsupported": 0,
        "allowed": allowed,
        "strict": (n - partial) / n,
        "strict_passed": partial <= allowed if strict_passed is None else strict_passed,
    }


def _item(item_id: str, verdict: str, claims: tuple[str, ...] = ("supported",)) -> dict:
    return {
        "item_id": item_id,
        "verdict": verdict,
        "claims": [{"claim": f"c{i}", "verdict": v} for i, v in enumerate(claims)],
    }


# --- R1~R3 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("partials", "k", "stable", "direction"),
    [
        ([7, 11, 10, 5], 0, True, "미달"),
        ([1, 2, 3, 0], 4, True, "통과"),
        ([2, 9, 3, 8], 2, False, "혼재"),
    ],
)
def test_r1_counts_runs_within_allowed_partials(
    partials: list[int], k: int, stable: bool, direction: str
) -> None:
    out = p14.r1_verdict([_run(x) for x in partials])
    assert (out["k"], out["stable"], out["direction"]) == (k, stable, direction)
    assert out["consistent_with_strict_flag"] is True


def test_allowed_partials_is_floor_of_seven_percent() -> None:
    assert [int(0.07 * n) for n in (43, 44, 100)] == [3, 3, 7]


def test_r2_needs_both_conditions() -> None:
    runs = [_run(7), _run(11), _run(10), _run(5)]  # 풀링 33/176
    weak = p14.r2_verdict(runs, (13, 44))
    assert weak["above_max"] is True and weak["effect"] is False  # p≈0.09
    strong = p14.r2_verdict(runs, (30, 44))
    assert strong["effect"] is True and strong["p_one_sided"] < 0.05
    not_above = p14.r2_verdict(runs, (10, 44))  # 최대 비율(11/44)보다 작다
    assert not_above["above_max"] is False and not_above["effect"] is False


def test_r3_two_sided() -> None:
    runs = [_run(7), _run(11), _run(10), _run(5)]
    assert p14.r3_verdict(runs, (14, 108))["effect"] is False
    assert p14.r3_verdict(runs, (2, 108))["effect"] is True


# --- C. judge 재현성 -------------------------------------------------------------------------


def _passes() -> list[list[dict]]:
    base = ["supported"] * 8 + ["partially_supported"] * 2
    p2 = list(base)
    p2[0] = "partially_supported"  # 한 항목만 뒤집힘
    p3 = list(base)
    return [[_item(f"i{i}", v) for i, v in enumerate(p)] for p in (base, p2, p3)]


def test_reproducibility_counts_flips_and_partial_range() -> None:
    rep = p14.judge_reproducibility(_passes())
    assert rep["n"] == 10 and rep["flipped_strict"] == 1 and rep["flipped_verdict3"] == 1
    assert rep["partial_per_pass"] == [2, 3, 2] and rep["partial_range"] == 1
    assert rep["agreement_mean"] == pytest.approx((0.9 + 1.0 + 0.9) / 3)
    assert p14.r6_verdict(rep) is False
    assert p14.r5_verdict(rep) == "보통 이상"


def test_r5_threshold_and_na() -> None:
    assert p14.r5_verdict({"kappa_mean": 0.59}).startswith("judge 노이즈")
    assert p14.r5_verdict({"kappa_mean": None}) == "n/a"
    assert p14.r6_verdict({"partial_range": 2}) is True


def test_reproducibility_rejects_misaligned_passes() -> None:
    a = [_item("a", "supported")]
    b = [_item("b", "supported")]
    with pytest.raises(ValueError, match="항목 ID"):
        p14.judge_reproducibility([a, b])


def test_claim_agreement_uses_positions_only_when_counts_match() -> None:
    p1 = [
        _item("a", "supported", ("supported", "partial")),
        _item("b", "supported", ("supported",)),
    ]
    p2 = [
        _item("a", "supported", ("supported", "partial")),
        _item("b", "supported", ("supported", "x")),
    ]
    got = p14.claim_agreement([p1, p2])
    assert got["same_claim_count_items"] == 1 and got["position_pairs"] == 2
    assert got["position_agreement"] == 1.0 and got["first_claim_agreement"] == 1.0
    assert got["claims_per_pass"] == [3, 4]


# --- D. 사람 판정 ----------------------------------------------------------------------------


def test_human_vs_judge_majority_and_small_n() -> None:
    passes = [
        [_item("a", "supported"), _item("b", "partially_supported")],
        [_item("a", "supported"), _item("b", "partially_supported")],
        [_item("a", "partially_supported"), _item("b", "supported")],
    ]
    sheet = [
        {
            "sheet_id": "h01",
            "item_id": "a",
            "corp_name": "가",
            "human_verdict": "partially_supported",
        },
        {
            "sheet_id": "h02",
            "item_id": "b",
            "corp_name": "나",
            "human_verdict": "partially_supported",
        },
    ]
    rows = p14.human_vs_judge(sheet, passes)
    assert [r["majority"] for r in rows] == ["supported", "partially_supported"]
    assert [r["match"] for r in rows] == [False, True]
    assert [r["strict_match"] for r in rows] == [False, True]


def test_human_vs_judge_without_majority_is_none() -> None:
    passes = [[_item("a", v)] for v in ("supported", "partially_supported", "unsupported")]
    sheet = [{"sheet_id": "h1", "item_id": "a", "corp_name": "가", "human_verdict": "supported"}]
    assert p14.human_vs_judge(sheet, passes)[0]["match"] is None


# --- E. E6 ---------------------------------------------------------------------------------


def _gap_pass(scores: list[int], overall: float) -> dict:
    axes = p14.GAP_AXES
    items = [
        {
            "item_id": f"x#{i}",
            "error": None,
            "scores": {ax: {"score": s, "note": ""} for ax in axes},
        }
        for i, s in enumerate(scores)
    ]
    metrics = {"mean_overall": overall, **{f"mean_{ax}": sum(scores) / len(scores) for ax in axes}}
    return {"metrics": metrics, "config": {"items": items, "cost_usd": 0.5}}


def test_e6_noise_range_and_identical_passes() -> None:
    same = [_gap_pass([4, 5, 3, 4], 4.0) for _ in range(4)]
    out = p14.e6_noise(same)
    assert out["range"] == 0 and out["item_sd_max"] == 0
    assert all(k == pytest.approx(1.0) for k in out["axis_kappa"].values())
    noisy = [_gap_pass([4, 5, 3, 4], v) for v in (4.45, 4.37, 4.43, 4.40)]
    assert p14.e6_noise(noisy)["range"] == pytest.approx(0.08)


# --- E2 확장 보조 -----------------------------------------------------------------------------


def test_corp_names_reads_nested_ratio_definitions() -> None:
    expect = {
        "cells": [
            {"kind": "ratio_of", "num": {"corp": "가", "metric": "a"}, "den": {"corp": "나"}}
        ],
        "absent": [{"corp": "다"}],
    }
    assert p14._corp_names(expect) == {"가", "나", "다"}
    assert p14._corp_names({"reasons": ["x"]}) == set()


# --- 커밋된 실제 결과 --------------------------------------------------------------------------


def test_committed_results_match_reported_numbers() -> None:
    root = ROOT / "data" / "eval" / "results"
    runs = p14.e4_new_runs(root / "phase14")
    assert [r["partial"] for r in runs] == [7, 11, 10, 5]
    assert [r["n"] for r in runs] == [44, 44, 43, 43]
    assert {r["commit"] for r in runs} == {runs[0]["commit"]} and not any(r["dirty"] for r in runs)
    assert p14.r1_verdict(runs)["k"] == 0
    assert p14.medium_partial(root) == (13, 44)
    assert p14.prompt_series_pooled(root)[:2] == (14, 108)
    rep = p14.judge_reproducibility(p14.judge_passes(root / "phase14"))
    assert rep["flipped_strict"] == 2 and rep["partial_per_pass"] == [7, 8, 8]
    noise = p14.e6_noise(p14.e6_passes(root))
    assert noise["range"] < 0.10 and noise["n_items"] == 15
    assert an.read("2026-12-22_finance_qa_ext_medium", root)["metrics"]["correct"] == 40
