"""저장된 평가 결과 파일에서 Phase 14 무료 재분석(탐색적) 표를 만든다. 파일을 읽기만 한다."""

from __future__ import annotations

import json
import statistics
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jobbrief.eval_analysis import stats

RESULTS = Path("data/eval/results")
PRICE_IN, PRICE_OUT = 2.0, 10.0  # $ per 1M tokens (EVAL_LOG 기록과 같은 단가)


def read(name: str, root: Path = RESULTS) -> Any:
    """결과 파일(JSON)을 읽는다. 이름에는 확장자를 붙이지 않는다."""
    return json.loads((root / f"{name}.json").read_text(encoding="utf-8"))


def usd(input_tokens: int, output_tokens: int) -> float:
    """토큰 수로 계산한 비용($)."""
    return (input_tokens * PRICE_IN + output_tokens * PRICE_OUT) / 1_000_000


@dataclass(frozen=True)
class Rate:
    """k/n 비율과 Wilson 95% 구간."""

    label: str
    k: int
    n: int
    lo: float
    hi: float

    @property
    def p(self) -> float:
        """관측 비율."""
        return self.k / self.n


def rate(label: str, k: int, n: int) -> Rate:
    """라벨이 붙은 비율(Wilson 구간 포함)."""
    lo, hi = stats.wilson_interval(k, n)
    return Rate(label, k, n, lo, hi)


# --- E2 재무 질의 -------------------------------------------------------------------------


def e2_by_type(root: Path = RESULTS) -> list[Rate]:
    """시험용(1회차) 유형별 정답률과 전체. 3회 반복 중 첫 실행을 판정 기준으로 쓴다(사전 규칙)."""
    first = read("2026-12-21_finance_qa_test_medium_outputs", root)[0]
    by: dict[str, list[bool]] = {}
    for q in first:
        by.setdefault(q["type"], []).append(bool(q["correct"]))
    out = [rate(t, sum(v), len(v)) for t, v in sorted(by.items())]
    out.append(rate("전체", sum(sum(v) for v in by.values()), sum(len(v) for v in by.values())))
    return out


def e2_repeat_accuracy(root: Path = RESULTS) -> list[Rate]:
    """시험용 3회 반복 각각의 정답률."""
    runs = read("2026-12-21_finance_qa_test_medium_outputs", root)
    return [rate(f"반복 {i}", sum(q["correct"] for q in r), len(r)) for i, r in enumerate(runs, 1)]


def e2_question_costs(root: Path = RESULTS) -> dict[str, list[float]]:
    """시험용 질문별 비용($)·지연(초). 3회 반복을 펼친 값."""
    runs = read("2026-12-21_finance_qa_test_medium_outputs", root)
    qs = [q for r in runs for q in r]
    return {
        "cost": [usd(q["usage"]["input_tokens"], q["usage"]["output_tokens"]) for q in qs],
        "seconds": [float(q["seconds"]) for q in qs],
    }


# --- effort -------------------------------------------------------------------------------


def effort_table(root: Path = RESULTS) -> list[dict[str, Any]]:
    """effort별(워밍업 제외) 평균 시간·비용·추론 토큰. effort_probe 7회 기준."""
    runs = [r for r in read("2026-12-21_effort_probe", root) if not r["warmup"]]
    rows = []
    for effort in ("high", "medium", "low"):
        rs = [r for r in runs if r["effort"] == effort]
        if not rs:
            continue
        think = [sum(c.get("thinking_tokens") or 0 for c in r["calls"]) for r in rs]
        out = [sum(c["output_tokens"] for c in r["calls"]) for r in rs]
        rows.append(
            {
                "effort": effort,
                "runs": len(rs),
                "seconds": statistics.fmean(r["seconds"] for r in rs),
                "cost": statistics.fmean(r["cost_usd"] for r in rs),
                "output_tokens": statistics.fmean(out),
                "thinking_tokens": statistics.fmean(think),
            }
        )
    return rows


def ols(xs: list[float], ys: list[float]) -> tuple[float, float, float]:
    """단순 최소제곱 (기울기, 절편, 결정계수 R²)."""
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    slope = sxy / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys, strict=True))
    return slope, intercept, 1 - ss_res / ss_tot if ss_tot else 0.0


def call_time_regression(root: Path = RESULTS) -> dict[str, Any]:
    """호출 1건의 시간(초) 대 출력 토큰(추론 포함) 회귀. 워밍업 제외."""
    calls = [
        c
        for r in read("2026-12-21_effort_probe", root)
        if not r["warmup"]
        for c in r["calls"]
        if c.get("seconds")
    ]
    xs = [float(c["output_tokens"]) for c in calls]
    ys = [float(c["seconds"]) for c in calls]
    slope, intercept, r2 = ols(xs, ys)
    return {
        "n": len(calls),
        "points": list(zip(xs, ys, [c["effort"] for c in calls], strict=True)),
        "seconds_per_1k_tokens": slope * 1000,
        "intercept_seconds": intercept,
        "r2": r2,
    }


def e2_effort_dev(root: Path = RESULTS) -> dict[str, dict[str, float]]:
    """E2 개발용 12문항을 high·medium으로 한 번씩 돌린 결과(정답 수·비용·평균 지연)."""
    out = {}
    for effort in ("high", "medium"):
        m = read(f"2026-12-21_finance_qa_dev_{effort}_r1", root)["metrics"]
        out[effort] = {k: float(m[k]) for k in ("correct", "total", "cost_usd", "seconds_mean")}
    return out


# --- E8 속도 ------------------------------------------------------------------------------

PERF_FILES = {
    "기준선(12-15)": "2026-12-15_performance",
    "a+e 적용(12-16)": "2026-12-16_performance_a_e",
    "뉴스 제거(12-17)": "2026-12-17_performance_news_removed",
}


def perf_full_runs(name: str, root: Path = RESULTS) -> list[dict[str, Any]]:
    """전체 경로(full)로 끝난 회차들."""
    runs = read(name, root)["config"]["runs"]
    return [r for r in runs if r["expected_path"] == "full" and not r["crashed"]]


def perf_summary(root: Path = RESULTS) -> list[dict[str, Any]]:
    """파일별 전체 경로 시간 요약: 콜드 포함 p50·중앙값 부트스트랩 구간·평균·평균 비용."""
    rows = []
    for label, name in PERF_FILES.items():
        runs = perf_full_runs(name, root)
        secs = [float(r["seconds"]) for r in runs]
        lo, hi = stats.bootstrap_ci(secs, statistics.median)
        rows.append(
            {
                "label": label,
                "n": len(secs),
                "seconds": secs,
                "p50": statistics.median(secs),  # 기록된 p50과 같은 정의
                "median_ci": (lo, hi),
                "mean": statistics.fmean(secs),
                "min": min(secs),
                "max": max(secs),
                "mean_cost": statistics.fmean(float(r["cost_usd"]) for r in runs),
            }
        )
    return rows


def node_medians(name: str, root: Path = RESULTS) -> dict[str, float]:
    """전체 경로 회차들의 노드별 시간 중앙값(초)."""
    runs = perf_full_runs(name, root)
    nodes = sorted({n for r in runs for n in r["node_seconds"]})
    return {n: statistics.median(r["node_seconds"].get(n, 0.0) for r in runs) for n in nodes}


# --- E4 근거성 ----------------------------------------------------------------------------

E4_FILES = {
    "기준선 v3·high (12-15)": "2026-12-15_groundedness",
    "b 출력 축소 (12-16)": "2026-12-16_groundedness_b",
    "b+d (12-16)": "2026-12-16_groundedness_d",
    "v6 (12-16)": "2026-12-16_groundedness_d2",
    "effort medium (12-21)": "2026-12-21_groundedness_effort_medium",
}


def e4_partial_rates(root: Path = RESULTS) -> list[Rate]:
    """실행별 '부분 지지' 항목 비율(k=부분 지지 수, n=판정 항목 수)."""
    out = []
    for label, name in E4_FILES.items():
        m = read(name, root)["metrics"]
        out.append(rate(label, int(m["items_partially_supported"]), int(m["items_judged"])))
    return out


def e4_vs_baseline(root: Path = RESULTS) -> list[dict[str, Any]]:
    """기준선 대비 Fisher 양측 p(탐색적, 보정 없음)."""
    rates = e4_partial_rates(root)
    base = rates[0]
    return [
        {
            "label": r.label,
            "partial": f"{r.k}/{r.n}",
            "p_two_sided": stats.fisher_exact(r.k, r.n - r.k, base.k, base.n - base.k),
        }
        for r in rates[1:]
    ]


def e4_by_company(root: Path = RESULTS) -> dict[str, dict[str, tuple[int, int]]]:
    """실행별·회사별 (부분 지지 수, 항목 수). 항목 파일의 판정에서 센다."""
    out: dict[str, dict[str, tuple[int, int]]] = {}
    for label, name in E4_FILES.items():
        items = read(name.replace("groundedness", "groundedness_items", 1), root)
        per: dict[str, list[int]] = {}
        for it in items:
            slot = per.setdefault(it["corp_name"], [0, 0])
            slot[1] += 1
            slot[0] += item_is_partial(it)
        out[label] = {c: (v[0], v[1]) for c, v in per.items()}
    return out


def item_is_partial(item: dict[str, Any]) -> bool:
    """항목이 부분 지지인지(저장된 항목 판정 그대로)."""
    return item.get("verdict") == "partially_supported"


# --- E6 갭 ----------------------------------------------------------------------------------


def consistency_strata(name: str, root: Path = RESULTS) -> dict[str, list[float]]:
    """쌍별·요건별 일치율(최빈 판정 비율). 일관성 지표(쌍 평균의 평균)를 다시 만들 재료."""
    outs = [o for o in read(name, root) if o.get("error") is None]
    strata: dict[str, list[float]] = {}
    for pair in sorted({o["pair"] for o in outs}):
        runs = [o for o in outs if o["pair"] == pair]
        reqs = list(runs[0]["final"])
        strata[pair] = [
            max(Counter(r["final"].get(q, "MISSING") for r in runs).values()) / len(runs)
            for q in reqs
        ]
    return strata


def consistency_value(strata: dict[str, list[float]]) -> float:
    """기록된 일관성 계산과 같은 정의(쌍별 평균의 평균)."""
    return statistics.fmean(statistics.fmean(v) for v in strata.values())


def stratified_bootstrap_ci(
    strata: dict[str, list[float]], *, b: int = stats.BOOTSTRAP_B, seed: int = stats.BOOTSTRAP_SEED
) -> tuple[float, float]:
    """쌍 안에서 요건을 복원추출하는 일관성 부트스트랩 구간."""
    import random

    rng = random.Random(seed)
    vals = []
    for _ in range(b):
        means = []
        for v in strata.values():
            n = len(v)
            means.append(statistics.fmean(v[rng.randrange(n)] for _ in range(n)))
        vals.append(statistics.fmean(means))
    vals.sort()
    return vals[int(0.025 * b)], vals[min(b - 1, int(0.975 * b))]


GAP_AXES = ("accuracy", "evidence", "actionability", "coverage", "no_exaggeration")


def judge_score_counts(name: str, root: Path = RESULTS) -> dict[str, Counter[int]]:
    """E6 judge 축별 점수 분포(항목 15개)."""
    items = [i for i in read(name, root)["config"]["items"] if not i.get("error")]
    return {ax: Counter(int(i["scores"][ax]["score"]) for i in items) for ax in GAP_AXES}


def judge_item_means(name: str, root: Path = RESULTS) -> list[float]:
    """E6 judge 항목별 5축 평균(NA 제외)."""
    out = []
    for i in read(name, root)["config"]["items"]:
        if i.get("error"):
            continue
        scores = [
            i["scores"][ax]["score"] for ax in GAP_AXES if i["scores"][ax]["score"] is not None
        ]
        out.append(statistics.fmean(scores))
    return out


# --- E7 -------------------------------------------------------------------------------------


def e7_rates(root: Path = RESULTS) -> list[Rate]:
    """E7 v1·v2의 탐지·오탐 비율(심은 흠 7개, 흠 없는 쌍 33개)."""
    out = []
    for label, name in (("v1", "2026-12-15_review_judge"), ("v2", "2026-12-16_review_judge_v2")):
        m = read(name, root)["metrics"]
        out.append(rate(f"{label} 탐지", int(m["detected_pairs"]), int(m["planted_pairs"])))
        out.append(rate(f"{label} 오탐", int(m["false_alarm_pairs"]), int(m["clean_pairs"])))
    return out
