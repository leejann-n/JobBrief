"""eval_analysis.stats: 알려진 값과 scipy 교차 검증(있을 때만)."""

from __future__ import annotations

import itertools

import pytest

from jobbrief.eval_analysis import stats


def test_wilson_matches_recorded_e2_interval() -> None:
    """E2 시험용 29/30의 기록된 구간(0.833–0.994)과 같다."""
    lo, hi = stats.wilson_interval(29, 30)
    assert round(lo, 3) == 0.833 and round(hi, 3) == 0.994


def test_wilson_edges_and_errors() -> None:
    lo, hi = stats.wilson_interval(0, 12)
    assert lo == 0.0 and 0.2 < hi < 0.3  # rule of three와 같은 크기
    assert stats.wilson_interval(12, 12)[1] == 1.0
    with pytest.raises(ValueError):
        stats.wilson_interval(3, 2)
    with pytest.raises(ValueError):
        stats.wilson_interval(0, 0)


def test_fisher_known_values() -> None:
    assert stats.fisher_exact(3, 1, 1, 3) == pytest.approx(0.4857142857, abs=1e-9)
    assert stats.fisher_exact(3, 1, 1, 3, "greater") == pytest.approx(0.2428571429, abs=1e-9)
    assert stats.fisher_exact(3, 1, 1, 3, "less") == pytest.approx(0.9857142857, abs=1e-9)
    assert stats.fisher_exact(5, 5, 5, 5) == pytest.approx(1.0)


def test_fisher_matches_scipy_on_grid() -> None:
    scipy_stats = pytest.importorskip("scipy.stats")
    for a, b, c, d in itertools.product(range(0, 7), range(0, 7), range(0, 7), range(1, 7)):
        if a + b + c + d == 0:
            continue
        for alt in ("two-sided", "greater", "less"):
            expected = scipy_stats.fisher_exact([[a, b], [c, d]], alternative=alt)[1]
            assert stats.fisher_exact(a, b, c, d, alt) == pytest.approx(expected, abs=1e-9)


def test_fisher_r2_shape() -> None:
    """R2: medium 13/44 대 높은 부분 지지가 없는 풀링(예 3/172)이면 단측 p가 매우 작다."""
    assert stats.fisher_exact(13, 31, 3, 169, "greater") < 0.001
    # 같은 비율이면 유의하지 않다
    assert stats.fisher_exact(13, 31, 51, 121, "greater") > 0.3


def test_kappa_known() -> None:
    assert stats.cohens_kappa([1, 1, 0, 0], [1, 0, 0, 0]) == pytest.approx(0.5)
    assert stats.cohens_kappa(["a", "b"], ["a", "b"]) == pytest.approx(1.0)
    assert stats.cohens_kappa(["a", "a"], ["a", "a"]) is None  # 범주가 하나뿐이면 정의되지 않음


def test_weighted_kappa() -> None:
    cats = [1, 2, 3, 4, 5]
    assert stats.weighted_kappa([1, 3, 5, 4], [1, 3, 5, 4], cats) == pytest.approx(1.0)
    near = stats.weighted_kappa([1, 3, 5, 4], [2, 3, 5, 4], cats)
    far = stats.weighted_kappa([1, 3, 5, 4], [5, 3, 5, 4], cats)
    assert near is not None and far is not None and far < near < 1.0  # 멀리 어긋날수록 더 깎임
    assert stats.weighted_kappa([4, 4, 4], [4, 4, 4], cats) is None


def test_pairwise_flip_helpers() -> None:
    passes = [["s", "s", "p", "s"], ["s", "p", "p", "s"], ["s", "s", "p", "s"]]
    assert stats.flipped_indices(passes) == [1]
    assert stats.pairwise_agreement(passes) == pytest.approx((0.75 + 1.0 + 0.75) / 3)
    k = stats.mean_pairwise_kappa(passes)
    assert k is not None and 0 < k < 1
    assert stats.mean_pairwise_kappa([["s", "s"], ["s", "s"]]) is None
    with pytest.raises(ValueError):
        stats.pairwise_agreement([["s"]])


def test_bootstrap_is_seeded_and_contains_mean() -> None:
    values = [float(v) for v in (3, 9, 4, 12, 7, 1, 15, 6, 8, 2, 11, 5, 14, 10, 13)]
    ci1 = stats.bootstrap_ci(values, b=2000)
    ci2 = stats.bootstrap_ci(values, b=2000)
    assert ci1 == ci2  # 시드 고정
    assert ci1[0] < stats.mean(values) < ci1[1]
    assert stats.bootstrap_ci(values, b=2000, seed=1) != ci1  # 시드가 다르면 달라짐


def test_cluster_bootstrap_degenerate_and_spread() -> None:
    same = stats.cluster_bootstrap_ci([[1.0, 1.0], [1.0]], b=500)
    assert same == (1.0, 1.0)
    lo, hi = stats.cluster_bootstrap_ci([[0.0, 0.0], [10.0, 10.0]], b=2000)
    assert lo == 0.0 and hi == 10.0  # 묶음 단위라 값이 묶음 안에서 같이 움직인다


def test_sd_and_errors() -> None:
    assert stats.sample_sd([1.0]) is None
    assert stats.sample_sd([1.0, 3.0]) == pytest.approx(2**0.5)
    with pytest.raises(ValueError):
        stats.mean([])
    with pytest.raises(ValueError):
        stats.bootstrap_ci([])
