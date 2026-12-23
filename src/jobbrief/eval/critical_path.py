"""브리프 그래프의 임계 경로 계산: 같은 회차의 노드 시간으로 옛 구조와 새 구조를 짝지어 비교한다.

- 옛 구조: 파싱 → 회사 식별 → 준비 → [스냅샷 ∥ 뉴스 ∥ 리스크] → 경험 → 갭 → 핵심 요약
- 새 구조: 준비 이후 [뉴스] ∥ [(스냅샷 ∥ 리스크 ∥ 경험) → 갭] → 핵심 요약

기준선(2026-12-15 E8, 옛 구조) 8회에서 옛 구조 공식은 기록된 회차 시간과 0.1초 이내로 맞았다.
같은 노드 시간으로 두 구조를 계산하면 구조 변경 효과를 추가 실행 없이 짝지어 볼 수 있다.
"""

from __future__ import annotations

import statistics
from collections.abc import Mapping

HEAD_NODES = ("parse_posting", "resolve_company", "prepare_company_data")


def _head(nodes: Mapping[str, float]) -> float:
    return sum(nodes.get(n, 0.0) for n in HEAD_NODES)


def old_structure_seconds(nodes: Mapping[str, float]) -> float:
    """옛 구조의 예상 소요: 병렬 세 노드의 최댓값 뒤에 경험·갭·핵심 요약이 이어진다."""
    parallel = max(nodes.get(n, 0.0) for n in ("company_snapshot", "news_digest", "risk_analysis"))
    tail = sum(nodes.get(n, 0.0) for n in ("load_experiences", "gap_analysis", "key_summary"))
    return _head(nodes) + parallel + tail


def new_structure_seconds(nodes: Mapping[str, float]) -> float:
    """새 구조의 예상 소요: 갭 가지와 뉴스 가지 중 늦게 끝나는 쪽 뒤에 핵심 요약이 온다."""
    # 리스크 가지는 분석 뒤에 근거 검증(Phase 18, 꺼져 있으면 시간 없음)이 이어진다.
    risk_branch = nodes.get("risk_analysis", 0.0) + nodes.get("verify_risks", 0.0)
    gap_branch = max(
        nodes.get("company_snapshot", 0.0), risk_branch, nodes.get("load_experiences", 0.0)
    ) + nodes.get("gap_analysis", 0.0)
    return (
        _head(nodes)
        + max(nodes.get("news_digest", 0.0), gap_branch)
        + nodes.get("key_summary", 0.0)
    )


def paired_summary(rows: list[tuple[float, Mapping[str, float]]]) -> dict[str, float | int | None]:
    """(실측 초, 노드 시간) 회차 목록으로 구조 비교 지표를 만든다.

    실측이 새 구조에서 나왔다고 보고, 옛 구조 값은 실측에 (옛 공식 − 새 공식)을 더해 추정한다.
    `model_residual`은 실측과 새 공식의 차이(조립 등 노드 밖 시간)로, 작을수록 공식이 맞다.
    """
    if not rows:
        return {
            "paired_runs": 0,
            "old_structure_p50_seconds": None,
            "gap_decoupling_gain_mean_seconds": None,
            "gap_decoupling_gain_runs": 0,
            "model_residual_mean_seconds": None,
        }
    gains = [old_structure_seconds(n) - new_structure_seconds(n) for _, n in rows]
    old_estimates = [seconds + gain for (seconds, _), gain in zip(rows, gains, strict=True)]
    residuals = [seconds - new_structure_seconds(n) for seconds, n in rows]
    return {
        "paired_runs": len(rows),
        "old_structure_p50_seconds": round(statistics.median(old_estimates), 2),
        "gap_decoupling_gain_mean_seconds": round(statistics.fmean(gains), 2),
        "gap_decoupling_gain_runs": sum(g > 0.5 for g in gains),
        "model_residual_mean_seconds": round(statistics.fmean(residuals), 2),
    }
