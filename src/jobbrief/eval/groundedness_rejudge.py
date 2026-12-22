"""E4 judge만 다시 돌리기(Phase 14 사전 등록 C): 저장해 둔 생성 결과를 같은 judge로 다시 채점한다.

생성(`analyze_risks`)은 하지 않는다. 한 번 생성한 리스크·사업 방향 항목
(`groundedness_risks_*.json`)을 읽고, 그 항목이 인용한 청크 전문은 색인(Chroma)에서 청크 ID로
복원해 `_judge_company`에 그대로 넘긴다. 항목 ID·채점 코드·판정 계산이 원래 실행과 같아서
pass 사이를 항목 단위로 비교할 수 있다.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from jobbrief.analysis.risk import DropStats, RiskTrace
from jobbrief.config import Settings, get_settings
from jobbrief.eval.common import SuiteResult
from jobbrief.eval.groundedness import (
    DEFAULT_CORPS,
    ItemRecord,
    _judge_company,
    compute_result,
)
from jobbrief.llm.client import LLMClient
from jobbrief.rag.store import ReportStore
from jobbrief.schemas.brief import RiskAnalysis


def saved_risks_path(run_dir: Path, corp_code: str) -> Path:
    """생성 결과 파일 경로(`groundedness_risks_<회사코드>.json`)."""
    return run_dir / f"groundedness_risks_{corp_code}.json"


def load_saved_risks(run_dir: Path, corp_code: str) -> tuple[RiskAnalysis, DropStats]:
    """저장된 생성 결과(분석 + 제거 집계)를 읽는다. 파일이 없으면 FileNotFoundError."""
    data = json.loads(saved_risks_path(run_dir, corp_code).read_text(encoding="utf-8"))
    return RiskAnalysis.model_validate(data["analysis"]), DropStats(**data["stats"])


def rejudge_suite(
    judge_llm: LLMClient,
    store: ReportStore,
    run_dir: Path,
    *,
    corps: Sequence[tuple[str, str]] = DEFAULT_CORPS,
    settings: Settings | None = None,
    extra_config: dict[str, Any] | None = None,
) -> tuple[SuiteResult, list[ItemRecord], dict[str, list[str]]]:
    """저장된 생성 결과 `run_dir`을 judge로 다시 채점한다.

    반환은 `run_groundedness_suite`와 같은 모양이다: (SuiteResult, 항목 기록, {item_id: 청크 전문}).
    인용 청크가 색인에 없으면 그 항목의 근거를 복원할 수 없으므로 즉시 예외를 낸다.
    """
    settings = settings or get_settings()
    records: list[ItemRecord] = []
    texts: dict[str, list[str]] = {}
    total = DropStats()
    names: list[str] = []
    without_citation = 0
    for corp_name, corp_code in corps:
        analysis, stats = load_saved_risks(run_dir, corp_code)
        if not analysis.available:
            continue
        items = [*analysis.risks, *analysis.business_direction]
        ids = [c.ref for it in items for c in it.citations]
        pool = store.chunks_by_id(ids)
        missing = sorted(set(ids) - set(pool))
        if missing:
            raise RuntimeError(
                f"{corp_name}: 인용 청크 {len(missing)}개가 색인에 없습니다(예: {missing[:3]}). "
                "생성 때와 같은 색인으로만 다시 채점할 수 있습니다."
            )
        names.append(corp_name)
        for fld in (
            "raw_items",
            "dropped_no_chunk_ids",
            "dropped_unknown_ids",
            "dropped_empty_text",
        ):
            setattr(total, fld, getattr(total, fld) + getattr(stats, fld))
        without_citation += sum(not it.citations for it in items)
        recs, txt = _judge_company(
            judge_llm, corp_name, corp_code, RiskTrace(analysis=analysis, pool=pool, stats=stats)
        )
        records += recs
        texts.update(txt)
    if not names:
        raise RuntimeError(f"{run_dir}에 저장된 생성 결과가 없습니다.")
    usage = getattr(judge_llm, "usage", None)
    config: dict[str, Any] = {
        "mode": "judge_only",
        "source_run_dir": run_dir.name,
        "corps": names,
        "judge_model": settings.llm_model,
        "judge_effort": getattr(judge_llm, "effort", None),
        "judge_prompt": "prompts/shared/judge_groundedness.md",
        "llm_calls": usage.calls if usage else None,
        "input_tokens": usage.input_tokens if usage else None,
        "output_tokens": usage.output_tokens if usage else None,
        **(extra_config or {}),
    }
    result = compute_result(
        records,
        total,
        corps=names,
        config=config,
        notes=[
            "생성은 하지 않고 저장된 생성 결과를 같은 judge로 다시 채점했다(judge만 반복).",
            "judge는 생성과 같은 모델이다(자기 출력 채점 편향 가능).",
        ],
        final_without_citation=without_citation,
    )
    return result, records, texts
