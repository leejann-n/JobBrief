"""평가 결과 공통 형식: SuiteResult, JSON 저장, 콘솔 표."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class SuiteResult(BaseModel):
    """suite 하나의 실행 결과. `data/eval/results/{date}_{suite}.json`으로 저장된다."""

    suite: str
    run_date: str  # YYYY-MM-DD
    metrics: dict[str, float | int | bool | None]  # 요약 지표(목표 대비 판정 포함)
    breakdown: dict[str, dict[str, float]] = Field(default_factory=dict)  # 항목별 세부 표
    failures: list[dict[str, Any]] = Field(default_factory=list)  # 실패 사례
    config: dict[str, Any] = Field(default_factory=dict)  # 입력 파일, 모델명 등 재현 정보
    notes: list[str] = Field(default_factory=list)


def default_results_dir() -> Path:
    """결과 저장 폴더(`{DATA_DIR}/eval/results`)."""
    from jobbrief.config import get_settings

    return get_settings().data_dir / "eval" / "results"


def save_result(
    result: SuiteResult, results_dir: Path | None = None, tag: str | None = None
) -> Path:
    """결과를 `{run_date}_{suite}.json`으로 저장한다(같은 날 재실행은 덮어쓴다).

    `tag`가 있으면 `{run_date}_{suite}_{tag}.json`으로 저장해 같은 날 여러 번 돌려도
    서로 덮어쓰지 않는다.
    """
    out_dir = results_dir or default_results_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{result.run_date}_{result.suite}{f'_{tag}' if tag else ''}.json"
    path.write_text(
        json.dumps(result.model_dump(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return path


def today_str() -> str:
    """오늘 날짜(YYYY-MM-DD)."""
    return date.today().isoformat()


def _fmt(value: object) -> str:
    if isinstance(value, bool):
        return "달성" if value else "미달"
    if isinstance(value, float):
        return f"{value:.3f}"
    return "-" if value is None else str(value)


def render_table(result: SuiteResult, max_failures: int = 20) -> str:
    """콘솔 출력용 요약 표와 실패 사례 목록."""
    lines = [f"== {result.suite} ({result.run_date}) =="]
    for key, val in result.metrics.items():
        base = key.removeprefix("strict_")
        if key.startswith("strict_") and base in result.metrics:
            continue  # 짝이 있는 strict 값은 아래에서 나란히 보여준다
        strict = result.metrics.get(f"strict_{key}")
        suffix = f"  |  strict: {_fmt(strict)}" if f"strict_{key}" in result.metrics else ""
        lines.append(f"  {key}: {_fmt(val)}{suffix}")
    for title, rows in result.breakdown.items():
        lines.append(f"-- {title} --")
        width = max((len(k) for k in rows), default=0)
        lines += [f"  {k.ljust(width)}  {_fmt(v)}" for k, v in rows.items()]
    if result.notes:
        lines += ["-- 참고 --", *[f"  {n}" for n in result.notes]]
    lines.append(f"-- 실패 사례 {len(result.failures)}건 --")
    for fail in result.failures[:max_failures]:
        lines.append("  " + ", ".join(f"{k}={_fmt(v)}" for k, v in fail.items()))
    if len(result.failures) > max_failures:
        lines.append(f"  ... 외 {len(result.failures) - max_failures}건 (결과 파일 참고)")
    return "\n".join(lines)
