"""E8 성능 평가: 브리프 생성 시간(p50/p95)과 회차별 토큰·비용.

- 가짜 공고 기준이다(`tests/fixtures/postings`). 결과에 항상 그렇게 표시한다.
- 회차는 공고를 번갈아(A, C, B, A, ...) 순차 실행한다. 첫 회차는 임베딩 모델 로드가 섞인 콜드다.
- 대표 지표(p50)는 "DART·색인이 있는 전체 경로"이고 오류 없이 끝난 회차만 쓴다. 노드가 실패해
  fallback으로 빨리 끝난 회차가 p50을 낮추지 않도록 따로 센다. 데이터 없음 경로는 따로 보고한다.
- 회차마다 중간 결과를 저장한다(중간에 끊겨도 앞선 측정값을 잃지 않도록).
"""

from __future__ import annotations

import json
import logging
import math
import statistics
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.eval.critical_path import paired_summary
from jobbrief.schemas.brief import JobBrief

logger = logging.getLogger(__name__)

TARGET_P50_SECONDS = 90.0
PARALLEL_NODES = ("company_snapshot", "news_digest", "risk_analysis")
# $ per 1M tokens, Claude Sonnet 5.5. 출처: Anthropic 공식 가격 문서
# https://platform.claude.com/docs/en/about-claude/pricing
# (docs.claude.com이 여기로 리디렉션), 2026-12-15 확인.
#   입력 $2 / 출력 $10 / 5분 캐시 쓰기 $2.50(입력의 1.25배) / 캐시 읽기 $0.10.
#   캐시 읽기는 일반 규칙(입력의 0.1배)의 예외로 Sonnet 5.5는 0.05배다(문서 각주 2).
#   1시간 캐시 쓰기는 $4(2배)인데 여기서는 5분 TTL 단가만 쓴다. 문서는 모델을 "Claude Sonnet 5.5"로
#   표기하며 API id(claude-sonnet-5-5)와의 대응은 문서에 인쇄돼 있지 않다.
PRICE_INPUT, PRICE_OUTPUT, PRICE_CACHE_READ, PRICE_CACHE_WRITE = 2.0, 10.0, 0.10, 2.50
PathKind = Literal["full", "no_data"]
# (공고 파일, 회수, 기대 경로). full = DART·색인 있음, no_data = DART 없음
DEFAULT_PLAN: tuple[tuple[str, int, PathKind], ...] = (
    ("posting_a.txt", 4, "full"),
    ("posting_c_hyundai.txt", 4, "full"),
    ("posting_b.txt", 2, "no_data"),
)


class RunRecord(BaseModel):
    """브리프 1회 생성 측정값."""

    index: int
    posting: str
    expected_path: PathKind
    observed_path: PathKind | None = None
    cold: bool = False
    seconds: float
    node_seconds: dict[str, float] = Field(default_factory=dict)
    usage: dict[str, int] = Field(default_factory=dict)
    cost_usd: float = 0.0
    node_errors: dict[str, str] = Field(default_factory=dict)
    crashed: str | None = None  # 예외로 브리프를 못 만든 경우의 오류 메시지

    @property
    def clean(self) -> bool:
        """브리프가 만들어졌고 노드 오류가 없으며 기대한 경로로 끝났다."""
        return (
            self.crashed is None
            and not self.node_errors
            and self.observed_path == self.expected_path
        )


def cost_usd(usage: dict[str, int]) -> float:
    """토큰 사용량으로 비용($)을 계산한다. 캐시 토큰은 입력 토큰과 별도로 센다."""
    return (
        usage.get("input_tokens", 0) * PRICE_INPUT
        + usage.get("output_tokens", 0) * PRICE_OUTPUT
        + usage.get("cache_read_tokens", 0) * PRICE_CACHE_READ
        + usage.get("cache_creation_tokens", 0) * PRICE_CACHE_WRITE
    ) / 1_000_000


def schedule(plan: tuple[tuple[str, int, PathKind], ...]) -> list[tuple[str, PathKind]]:
    """공고를 번갈아 배치한 실행 순서(시간대에 따른 편향이 한 공고에 몰리지 않게)."""
    left = {name: count for name, count, _ in plan}
    path = {name: p for name, _, p in plan}
    order: list[tuple[str, PathKind]] = []
    while any(left.values()):
        for name, _, _ in plan:
            if left[name] > 0:
                order.append((name, path[name]))
                left[name] -= 1
    return order


def percentile_nearest_rank(values: list[float], p: float) -> float | None:
    """최근접 순위 백분위수. 값이 20개 미만이면 p95는 최댓값과 같다."""
    if not values:
        return None
    ranked = sorted(values)
    return ranked[max(math.ceil(p * len(ranked)) - 1, 0)]


def _observed_path(brief: JobBrief) -> PathKind:
    avail = brief.data_availability
    return "full" if avail.get("dart") and avail.get("report") else "no_data"


def _delta(after: dict[str, int], before: dict[str, int]) -> dict[str, int]:
    return {k: after[k] - before.get(k, 0) for k in after}


def measure_run(
    index: int,
    posting: str,
    expected: PathKind,
    run: Callable[[str], JobBrief],
    text: str,
    usage_snapshot: Callable[[], dict[str, int]],
    clock: Callable[[], float] = time.perf_counter,
) -> RunRecord:
    """브리프 1회를 실행하며 시간·토큰을 잰다. 예외는 `crashed`로 기록하고 삼키지 않는다."""
    before = usage_snapshot()
    started = clock()
    rec = RunRecord(
        index=index, posting=posting, expected_path=expected, cold=index == 0, seconds=0
    )
    try:
        brief = run(text)
        rec.observed_path = _observed_path(brief)
        rec.node_seconds = dict(brief.timings)
        rec.node_errors = dict(brief.errors)
    except Exception as exc:
        logger.exception("브리프 생성 실패: %s", posting)
        rec.crashed = f"{type(exc).__name__}: {exc}"[:300]
    rec.seconds = round(clock() - started, 2)
    rec.usage = _delta(usage_snapshot(), before)
    rec.cost_usd = round(cost_usd(rec.usage), 4)
    return rec


def _stats(values: list[float], prefix: str) -> dict[str, float | int | None]:
    return {
        f"{prefix}_runs": len(values),
        f"{prefix}_p50_seconds": round(statistics.median(values), 2) if values else None,
        f"{prefix}_p95_seconds": percentile_nearest_rank(values, 0.95),
        f"{prefix}_min_seconds": min(values) if values else None,
        f"{prefix}_max_seconds": max(values) if values else None,
        f"{prefix}_mean_seconds": round(statistics.fmean(values), 2) if values else None,
    }


def summarize(records: list[RunRecord]) -> SuiteResult:
    """회차 기록을 지표·세부 표·실패 사례로 요약한다."""
    full = [r for r in records if r.expected_path == "full" and r.clean]
    warm = [r for r in full if not r.cold]
    nodata = [r for r in records if r.expected_path == "no_data" and r.clean]
    metrics: dict[str, float | int | bool | None] = {
        "runs": len(records),
        "runs_crashed": sum(r.crashed is not None for r in records),
        "runs_with_node_errors": sum(bool(r.node_errors) for r in records),
        "runs_path_mismatch": sum(
            r.crashed is None and r.observed_path != r.expected_path for r in records
        ),
        **_stats([r.seconds for r in full], "full"),
        **_stats([r.seconds for r in warm], "full_warm"),
        **_stats([r.seconds for r in nodata], "no_data"),
        "target_p50_seconds": TARGET_P50_SECONDS,
    }
    p50, p50_warm = metrics["full_p50_seconds"], metrics["full_warm_p50_seconds"]
    metrics["passed"] = None if p50 is None else p50 <= TARGET_P50_SECONDS
    metrics["warm_passed"] = None if p50_warm is None else p50_warm <= TARGET_P50_SECONDS
    # 같은 회차의 노드 시간으로 옛 구조(갭이 뉴스를 기다림)의 소요를 추정해 짝지어 비교한다
    paired = paired_summary([(r.seconds, r.node_seconds) for r in full if r.node_seconds])
    metrics |= {f"paired_{k}": v for k, v in paired.items()}
    ok = [r for r in records if r.crashed is None]
    metrics["calls_per_run_mean"] = _mean([r.usage.get("calls", 0) for r in ok])
    metrics["cost_usd_per_run_mean"] = _mean([r.cost_usd for r in ok], 4)
    metrics["cost_usd_full_per_run_mean"] = _mean([r.cost_usd for r in full], 4)
    metrics["cost_usd_total"] = round(sum(r.cost_usd for r in records), 4)
    for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens"):
        metrics[f"total_{key}"] = sum(r.usage.get(key, 0) for r in records)
    breakdown: dict[str, dict[str, float]] = {}
    nodes = sorted({n for r in full for n in r.node_seconds})
    breakdown["노드별 p50 초(전체 경로)"] = {
        n: round(statistics.median([r.node_seconds[n] for r in full if n in r.node_seconds]), 2)
        for n in nodes
    }
    breakdown["공고별 평균 초"] = {
        name: round(statistics.fmean([r.seconds for r in rs]), 2)
        for name in dict.fromkeys(r.posting for r in records)
        if (rs := [r for r in records if r.posting == name and r.crashed is None])
    }
    slowest = Counter(
        max(PARALLEL_NODES, key=lambda n: r.node_seconds.get(n, 0.0))
        for r in full
        if r.node_seconds
    )
    breakdown["병렬 구간 최장 노드(회수)"] = {n: float(slowest.get(n, 0)) for n in PARALLEL_NODES}
    failures = [
        {
            "run": r.index + 1,
            "posting": r.posting,
            "crashed": r.crashed,
            "node_errors": r.node_errors,
            "observed_path": r.observed_path,
            "expected_path": r.expected_path,
        }
        for r in records
        if not r.clean
    ]
    return SuiteResult(
        suite="performance",
        run_date=today_str(),
        metrics=metrics,
        breakdown=breakdown,
        failures=failures,
        notes=_notes(),
    )


def _mean(values: list[float], digits: int = 2) -> float | None:
    return round(statistics.fmean(values), digits) if values else None


def _notes() -> list[str]:
    return [
        "가짜 공고 기준(tests/fixtures/postings, 가짜 이력서). 실제 공고는 더 길 수 있다.",
        "대표 지표(full_*)는 DART·색인이 있는 회사의 오류 없는 회차다. 첫 회차는 임베딩 모델 "
        "로드가 섞인 콜드이고, full_warm_*는 그 회차를 뺀 값이다. "
        "판정은 콜드를 포함한 값이 기준이다.",
        "p50은 중앙값, p95는 최근접 순위다. 회차가 20 미만이라 p95는 최댓값과 같아 참고용이다.",
        "news_digest 노드는 DART 공시 목록만 만든다(네이버 수집·LLM 요약 없음). 뉴스를 쓰던 때의 "
        "결과와는 측정 조건이 달라 직접 비교할 수 없다. 실행 환경·시간대에 따라 LLM 지연이 "
        "달라진다.",
        "프롬프트 캐싱은 적용하지 않았다(cache_* 토큰 0이 정상). 적용 후 비교 기준으로 쓴다.",
        "paired_*: 같은 회차의 노드 시간으로 옛 구조(갭이 뉴스를 기다림)의 소요를 추정한 값이다. "
        "옛 구조 = 실측 + (옛 공식 − 새 공식)이며 측정값이 아니라 모델 추정이다. "
        "paired_model_residual_mean_seconds가 작을수록 공식이 실측과 맞는다.",
        "CLI(make_brief.py)는 임베딩 모델을 백그라운드로 미리 로드한다. 여기서는 그렇게 하지 않아 "
        "콜드 회차가 CLI보다 길게 나올 수 있다.",
        "비용 계산은 입력 $2 / 출력 $10 / 캐시 읽기 $0.10 / 5분 캐시 쓰기 $2.50 per 1M tokens"
        "(공식 가격 문서 기준, 출처는 performance.py 상수 주석).",
    ]


def run_performance_suite(
    run: Callable[[str], JobBrief],
    usage_snapshot: Callable[[], dict[str, int]],
    postings_dir: Path,
    *,
    plan: tuple[tuple[str, int, PathKind], ...] = DEFAULT_PLAN,
    out_dir: Path | None = None,
    config: dict[str, Any] | None = None,
) -> SuiteResult:
    """계획대로 브리프를 순차 생성하며 측정한다. 회차마다 `out_dir`에 중간 결과를 저장한다."""
    order = schedule(plan)
    records: list[RunRecord] = []
    for i, (name, expected) in enumerate(order):
        text = (postings_dir / name).read_text(encoding="utf-8-sig")
        logger.info("E8 %d/%d: %s", i + 1, len(order), name)
        records.append(measure_run(i, name, expected, run, text, usage_snapshot))
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "performance_runs.json").write_text(
                json.dumps([r.model_dump() for r in records], ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    result = summarize(records)
    result.config = {
        "plan": [list(p) for p in plan],
        "order": [n for n, _ in order],
        **(config or {}),
    }
    result.config["runs"] = [r.model_dump() for r in records]
    return result
