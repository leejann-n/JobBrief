"""임계 경로 계산 테스트: 2026-12-15 E8 기준선의 노드 시간으로 공식을 검증한다."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jobbrief.eval.critical_path import (
    new_structure_seconds,
    old_structure_seconds,
    paired_summary,
)
from jobbrief.eval.performance import RunRecord, summarize

BASELINE = Path(__file__).resolve().parents[1] / "data/eval/results/2026-12-15_performance.json"


def _nodes(news: float, risk: float, snap: float = 10.0, gap: float = 20.0) -> dict[str, float]:
    return {
        "parse_posting": 15.0,
        "resolve_company": 0.5,
        "prepare_company_data": 0.0,
        "company_snapshot": snap,
        "news_digest": news,
        "risk_analysis": risk,
        "load_experiences": 0.0,
        "gap_analysis": gap,
        "key_summary": 9.0,
    }


def test_news_slowest_gap_moves_earlier() -> None:
    nodes = _nodes(news=45.0, risk=40.0)
    assert old_structure_seconds(nodes) == pytest.approx(15.5 + 45 + 20 + 9)
    assert new_structure_seconds(nodes) == pytest.approx(15.5 + 40 + 20 + 9)


def test_risk_slowest_means_no_gain() -> None:
    nodes = _nodes(news=30.0, risk=40.0)
    assert old_structure_seconds(nodes) == pytest.approx(new_structure_seconds(nodes))


def test_slow_news_beyond_gap_branch_still_waits_for_news() -> None:
    nodes = _nodes(news=100.0, risk=10.0, gap=5.0)  # 갭 가지(15초)보다 뉴스가 훨씬 늦다
    assert new_structure_seconds(nodes) == pytest.approx(15.5 + 100 + 9)


def test_paired_summary_estimates_old_structure_from_measured() -> None:
    rows = [(90.0, _nodes(45.0, 40.0)), (80.0, _nodes(30.0, 40.0))]
    out = paired_summary(rows)
    assert out["paired_runs"] == 2 and out["gap_decoupling_gain_runs"] == 1
    assert out["gap_decoupling_gain_mean_seconds"] == pytest.approx(2.5)  # (5 + 0) / 2
    assert out["old_structure_p50_seconds"] == pytest.approx(87.5)  # 옛 구조 추정 (95, 80)의 중앙값
    assert out["model_residual_mean_seconds"] == pytest.approx(((90 - 84.5) + (80 - 84.5)) / 2)
    assert paired_summary([])["paired_runs"] == 0


def test_summarize_exposes_paired_metrics() -> None:
    rec = RunRecord(
        index=1,
        posting="a",
        expected_path="full",
        observed_path="full",
        seconds=84.5,
        node_seconds=_nodes(45.0, 40.0),
    )
    metrics = summarize([rec]).metrics
    assert metrics["paired_paired_runs"] == 1
    assert metrics["paired_gap_decoupling_gain_runs"] == 1


@pytest.mark.skipif(not BASELINE.exists(), reason="기준선 결과 파일이 없다")
def test_old_formula_reproduces_baseline_measured_seconds() -> None:
    """기준선(옛 구조)에서 옛 공식은 실측과 0.2초 이내로 맞는다(공식의 타당성 근거)."""
    runs = json.loads(BASELINE.read_text("utf-8"))["config"]["runs"]
    full = [r for r in runs if r["observed_path"] == "full" and not r["node_errors"]]
    assert len(full) == 8
    for r in full:
        assert abs(old_structure_seconds(r["node_seconds"]) - r["seconds"]) < 0.2
