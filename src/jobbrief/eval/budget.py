"""평가 실행의 LLM 비용 상한. 상한에 닿으면 다음 호출을 코드가 거부한다.

Phase 14 사전 등록 G의 단위 상한(E4 새 실행 $1.5, E4 judge만 $1.0, E6 judge만 $0.9)을 지키는 데
쓴다. 한 호출의 비용은 미리 알 수 없어서 "이미 쓴 비용이 상한 이상이면 거부"하며, 상한을
넘기는 폭은 호출 1건 이내다. 기록은 호출부가 이미 저장한 부분 결과(회사별 중간 파일)로 남는다.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from jobbrief.eval.performance import cost_usd
from jobbrief.llm.client import LLMClient, UsageCounter


class CostCapExceeded(RuntimeError):
    """누적 LLM 비용이 상한에 닿아 호출을 거부했다."""

    def __init__(self, spent: float, cap: float) -> None:
        super().__init__(f"LLM 비용 ${spent:.4f}가 상한 ${cap:.2f}에 닿아 멈췄습니다")
        self.spent, self.cap = spent, cap


class CostGuard:
    """여러 클라이언트의 사용량 카운터를 합쳐 상한을 확인한다."""

    def __init__(self, cap_usd: float) -> None:
        if cap_usd <= 0:
            raise ValueError("비용 상한은 0보다 커야 합니다")
        self.cap = cap_usd
        self._counters: dict[int, tuple[UsageCounter, float]] = {}

    def watch(self, client: Any) -> None:
        """클라이언트의 `usage` 카운터를 합산 대상에 넣는다(같은 카운터는 한 번만).

        `price_multiplier`(sonnet-5-5 단가 대비 배수, 다른 모델 judge용)가 있으면 비용에 곱한다.
        """
        usage = getattr(client, "usage", None)
        if usage is not None:
            self._counters[id(usage)] = (usage, float(getattr(client, "price_multiplier", 1.0)))

    def spent(self) -> float:
        """지금까지 쓴 비용($)."""
        return sum(cost_usd(c.snapshot()) * mult for c, mult in self._counters.values())

    def check(self) -> None:
        """상한에 닿았으면 `CostCapExceeded`."""
        spent = self.spent()
        if spent >= self.cap:
            raise CostCapExceeded(spent, self.cap)


class GuardedLLM:
    """`LLMClient`를 감싸 호출 직전마다 비용 상한을 확인한다. 나머지 속성은 그대로 넘긴다."""

    def __init__(self, inner: LLMClient, guard: CostGuard) -> None:
        self._inner = inner
        self._guard = guard
        guard.watch(inner)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def complete(self, system: str, user: str, **kw: Any) -> str:
        """상한 확인 후 호출."""
        self._guard.check()
        return self._inner.complete(system, user, **kw)

    def complete_json(self, system: str, user: str, schema: type, **kw: Any) -> Any:
        """상한 확인 후 호출."""
        self._guard.check()
        return self._inner.complete_json(system, user, schema, **kw)


def guarded(
    clients: Sequence[LLMClient], cap_usd: float | None
) -> tuple[list[LLMClient], CostGuard | None]:
    """상한이 있으면 모든 클라이언트를 같은 가드로 감싸 돌려준다(없으면 그대로)."""
    if cap_usd is None:
        return list(clients), None
    guard = CostGuard(cap_usd)
    return [GuardedLLM(c, guard) for c in clients], guard


def total_cost(clients: Sequence[Any]) -> float:
    """클라이언트들이 지금까지 쓴 LLM 비용($). 같은 카운터는 한 번만 센다."""
    guard = CostGuard(1.0)
    for c in clients:
        guard.watch(c)
    return guard.spent()
