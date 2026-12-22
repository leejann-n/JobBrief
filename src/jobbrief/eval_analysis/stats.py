"""작은 표본용 통계 함수(Wilson, Fisher, κ, 부트스트랩).

scipy 없이 표준 라이브러리만 쓴다(기본 설치·CI에는 scipy가 없다). 부트스트랩은 시드를 고정한다.
"""

from __future__ import annotations

import math
import random
from collections import Counter
from collections.abc import Callable, Hashable, Sequence
from itertools import combinations
from typing import Literal

BOOTSTRAP_SEED = 20261222  # EVALUATION.md "Phase 14 사전 등록" A의 시드
BOOTSTRAP_B = 10_000

Alternative = Literal["two-sided", "greater", "less"]


def wilson_interval(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    """이항 비율 k/n의 Wilson 점수 구간(기본 95%)."""
    if n <= 0 or not 0 <= k <= n:
        raise ValueError("0 <= k <= n, n > 0 이어야 합니다")
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def _hyper_pmf(x: int, row1: int, col1: int, total: int) -> float:
    """2x2 표의 왼쪽 위 칸이 x일 확률(주변합 고정, 초기하분포)."""
    return math.comb(col1, x) * math.comb(total - col1, row1 - x) / math.comb(total, row1)


def fisher_exact(a: int, b: int, c: int, d: int, alternative: Alternative = "two-sided") -> float:
    """2x2 표 [[a, b], [c, d]]의 Fisher 정확검정 p값.

    `greater`는 첫 행의 a/(a+b)가 둘째 행의 c/(c+d)보다 크다는 단측 대립가설이다.
    양측은 관측 표보다 확률이 같거나 작은 표의 확률을 모두 더한다(scipy와 같은 정의).
    """
    if min(a, b, c, d) < 0:
        raise ValueError("칸 값은 0 이상이어야 합니다")
    row1, col1, total = a + b, a + c, a + b + c + d
    if total == 0:
        raise ValueError("빈 표입니다")
    lo, hi = max(0, row1 + col1 - total), min(row1, col1)
    pmf = {x: _hyper_pmf(x, row1, col1, total) for x in range(lo, hi + 1)}
    if alternative == "greater":
        p = sum(v for x, v in pmf.items() if x >= a)
    elif alternative == "less":
        p = sum(v for x, v in pmf.items() if x <= a)
    elif alternative == "two-sided":
        cutoff = pmf[a] * (1 + 1e-7)
        p = sum(v for v in pmf.values() if v <= cutoff)
    else:
        raise ValueError(f"알 수 없는 대립가설: {alternative}")
    return min(1.0, p)


def mean(values: Sequence[float]) -> float:
    """산술 평균."""
    if not values:
        raise ValueError("빈 값 목록입니다")
    return sum(values) / len(values)


def sample_sd(values: Sequence[float]) -> float | None:
    """표본 표준편차(n-1). 값이 1개면 None."""
    if len(values) < 2:
        return None
    m = mean(values)
    return math.sqrt(sum((v - m) ** 2 for v in values) / (len(values) - 1))


def bootstrap_ci(
    values: Sequence[float],
    stat: Callable[[Sequence[float]], float] = mean,
    *,
    b: int = BOOTSTRAP_B,
    seed: int = BOOTSTRAP_SEED,
    alpha: float = 0.05,
) -> tuple[float, float]:
    """값을 복원추출하는 백분위 부트스트랩 구간."""
    if not values:
        raise ValueError("빈 값 목록입니다")
    rng = random.Random(seed)
    n = len(values)
    stats = sorted(stat([values[rng.randrange(n)] for _ in range(n)]) for _ in range(b))
    return stats[int(alpha / 2 * b)], stats[min(b - 1, int((1 - alpha / 2) * b))]


def cluster_bootstrap_ci(
    clusters: Sequence[Sequence[float]],
    stat: Callable[[Sequence[float]], float] = mean,
    *,
    b: int = BOOTSTRAP_B,
    seed: int = BOOTSTRAP_SEED,
    alpha: float = 0.05,
) -> tuple[float, float]:
    """묶음(예: 실행·회사) 단위로 복원추출한 뒤 펼쳐서 통계를 내는 부트스트랩 구간."""
    if not clusters:
        raise ValueError("빈 묶음 목록입니다")
    rng = random.Random(seed)
    n = len(clusters)
    out = []
    for _ in range(b):
        flat: list[float] = []
        for _ in range(n):
            flat.extend(clusters[rng.randrange(n)])
        out.append(stat(flat))
    out.sort()
    return out[int(alpha / 2 * b)], out[min(b - 1, int((1 - alpha / 2) * b))]


def cohens_kappa(a: Sequence[Hashable], b: Sequence[Hashable]) -> float | None:
    """두 평가자의 범주형 라벨 일치도 κ. 우연 일치가 1이면(범주가 하나뿐) None."""
    if len(a) != len(b) or not a:
        raise ValueError("같은 길이의 비어 있지 않은 라벨 목록이 필요합니다")
    n = len(a)
    po = sum(x == y for x, y in zip(a, b, strict=True)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb.get(k, 0) for k in ca) / (n * n)
    if math.isclose(pe, 1.0):
        return None
    return (po - pe) / (1 - pe)


def weighted_kappa(a: Sequence[int], b: Sequence[int], categories: Sequence[int]) -> float | None:
    """순서형 점수의 quadratic-weighted κ. 기대 불일치가 0이면 None."""
    if len(a) != len(b) or not a:
        raise ValueError("같은 길이의 비어 있지 않은 점수 목록이 필요합니다")
    k = len(categories)
    if k < 2:
        raise ValueError("범주가 2개 이상이어야 합니다")
    index = {c: i for i, c in enumerate(categories)}
    n = len(a)
    obs = [[0.0] * k for _ in range(k)]
    for x, y in zip(a, b, strict=True):
        obs[index[x]][index[y]] += 1 / n
    ra = [sum(row) for row in obs]
    cb = [sum(obs[i][j] for i in range(k)) for j in range(k)]
    num = den = 0.0
    for i in range(k):
        for j in range(k):
            w = (i - j) ** 2 / (k - 1) ** 2
            num += w * obs[i][j]
            den += w * ra[i] * cb[j]
    if math.isclose(den, 0.0):
        return None
    return 1 - num / den


def pairwise_agreement(passes: Sequence[Sequence[Hashable]]) -> float:
    """같은 항목을 여러 번 채점한 결과(pass)의 쌍별 일치율 평균."""
    if len(passes) < 2:
        raise ValueError("pass가 2개 이상이어야 합니다")
    rates = [
        sum(x == y for x, y in zip(p, q, strict=True)) / len(p) for p, q in combinations(passes, 2)
    ]
    return mean(rates)


def mean_pairwise_kappa(passes: Sequence[Sequence[Hashable]]) -> float | None:
    """pass 쌍별 κ의 평균. 계산할 수 있는 쌍이 하나도 없으면 None."""
    ks = [cohens_kappa(p, q) for p, q in combinations(passes, 2)]
    ok = [k for k in ks if k is not None]
    return mean(ok) if ok else None


def flipped_indices(passes: Sequence[Sequence[Hashable]]) -> list[int]:
    """pass 사이에 판정이 하나라도 갈린(만장일치가 아닌) 항목의 위치."""
    if not passes:
        raise ValueError("pass가 없습니다")
    return [i for i, col in enumerate(zip(*passes, strict=True)) if len(set(col)) > 1]
