"""E4 리스크 항목 근거성: 제품이 내는 `analyze_risks` 결과를 항목별로 LLM-judge가 채점한다.

- 대상: 색인된 4개사의 리스크·사업 방향 항목 전체(공고 없이 실행하므로 `relevance_to_job`은
  평가 밖).
- judge는 항목 1개당 1회 호출하고, 제목·설명을 주장 단위로 나눠 주장별로 판정한다. 항목 판정은
  코드가 계산한다(`item_verdict`). 청크는 `Citation.snippet`(200자)이 아니라 LLM에 준 전문을
  보여 준다.
- 점수는 lenient(`citation_accuracy`: supported+partial)와 strict(`strict_citation_accuracy`:
  supported만)를 함께 낸다. 목표는 둘 다 ≥ 0.9, 출처 누락(제거 전 기준) 0건이며 실행 전에 고정한다.
- judge는 기본적으로 생성 모델과 같은 `LLM_MODEL`이다(자기 출력 채점 편향). 결과에 모델명을 남기고
  사람 표본 점검(`groundedness_review.py`)으로 확인한다.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from jobbrief.analysis.risk import (
    ChunkRetriever,
    DropStats,
    RiskTrace,
    analyze_risks_traced,
    format_chunks,
)
from jobbrief.config import Settings, get_settings
from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.llm.client import LLMClient, LLMOutputError
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.brief import RiskItem
from jobbrief.schemas.report import RetrievedChunk

logger = logging.getLogger(__name__)

TARGET_ACCURACY = 0.9  # docs/EVALUATION.md E4 목표
DEFAULT_CORPS: tuple[tuple[str, str], ...] = (
    ("삼성전자", "00126380"),
    ("이마트", "00872984"),
    ("현대자동차", "00164742"),
    ("신한지주", "00382199"),
)

ClaimVerdict = Literal["supported", "partial", "unsupported"]
ItemVerdict = Literal["supported", "partially_supported", "unsupported"]
Kind = Literal["risk", "business_direction"]


class ClaimJudgement(BaseModel):
    """judge가 내린 주장 하나의 판정."""

    claim: str
    verdict: ClaimVerdict
    evidence_chunk_id: str | None = None
    note: str | None = None


class _JudgeResponse(BaseModel):
    claims: list[ClaimJudgement] = Field(min_length=1)


class ItemRecord(BaseModel):
    """항목 하나의 채점 기록. 청크 전문은 넣지 않는다(사람 점검 시트에만 쓴다)."""

    item_id: str  # {corp_code}:{kind}:{순번}
    corp_name: str
    kind: Kind
    title: str
    description: str
    chunk_ids: list[str]
    claims: list[ClaimJudgement] = Field(default_factory=list)
    verdict: ItemVerdict | None = None  # judge 호출이 실패하면 None
    error: str | None = None
    invalid_evidence: int = 0  # 인용 밖 chunk_id를 근거로 댄 supported 주장 수


def item_verdict(claims: list[ClaimJudgement]) -> ItemVerdict:
    """주장별 판정에서 항목 판정을 계산한다.

    모두 supported면 supported, 첫 주장(제목)이 unsupported이거나 supported인 주장이 하나도 없으면
    unsupported, 그 외는 partially_supported.
    """
    verdicts = [c.verdict for c in claims]
    if all(v == "supported" for v in verdicts):
        return "supported"
    if verdicts[0] == "unsupported" or "supported" not in verdicts:
        return "unsupported"
    return "partially_supported"


def judge_item(
    llm: LLMClient,
    company_name: str,
    report_year: int | None,
    kind: Kind,
    item: RiskItem,
    pool: dict[str, RetrievedChunk],
) -> tuple[list[ClaimJudgement], int]:
    """항목 1개를 judge 1회로 채점한다. (주장 판정 목록, 근거 ID가 인용 밖인 supported 수)."""
    cited = [pool[c.ref] for c in item.citations if c.ref in pool]
    prompt = load_prompt(
        "shared/judge_groundedness.md",
        company_name=company_name,
        report_year=report_year if report_year is not None else "(미상)",
        item_kind="리스크" if kind == "risk" else "사업 방향",
        title=item.title,
        description=item.description,
        chunks=format_chunks(cited),
    )
    response = llm.complete_json(prompt.system, prompt.user, _JudgeResponse, max_tokens=4096)
    ids = {c.chunk_id for c in cited}
    invalid = sum(
        1 for c in response.claims if c.verdict == "supported" and c.evidence_chunk_id not in ids
    )
    return response.claims, invalid


def _save_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _judge_company(
    llm: LLMClient, corp_name: str, corp_code: str, trace: RiskTrace
) -> tuple[list[ItemRecord], dict[str, list[str]]]:
    """회사 1곳의 모든 항목을 채점한다. 두 번째 값은 {item_id: 인용 청크 전문(시트용)}."""
    records: list[ItemRecord] = []
    texts: dict[str, list[str]] = {}
    groups: list[tuple[Kind, list[RiskItem]]] = [
        ("risk", trace.analysis.risks),
        ("business_direction", trace.analysis.business_direction),
    ]
    for kind, items in groups:
        for i, item in enumerate(items, start=1):
            rec = ItemRecord(
                item_id=f"{corp_code}:{kind}:{i}",
                corp_name=corp_name,
                kind=kind,
                title=item.title,
                description=item.description,
                chunk_ids=[c.ref for c in item.citations],
            )
            texts[rec.item_id] = [
                f"[{c.chunk_id}] ({c.location}) {c.text.strip()}"
                for c in (trace.pool[x] for x in rec.chunk_ids if x in trace.pool)
            ]
            try:
                rec.claims, rec.invalid_evidence = judge_item(
                    llm, corp_name, trace.analysis.report_year, kind, item, trace.pool
                )
                rec.verdict = item_verdict(rec.claims)
            except LLMOutputError as exc:
                rec.error = str(exc)[:200]
                logger.error("judge 실패: %s (%s)", rec.item_id, exc)
            records.append(rec)
    return records, texts


def compute_result(
    records: list[ItemRecord],
    stats: DropStats,
    *,
    corps: list[str],
    config: dict[str, Any],
    notes: list[str],
    final_without_citation: int,
) -> SuiteResult:
    """채점 기록을 지표·회사별 표·실패 사례로 요약한다."""
    judged = [r for r in records if r.verdict is not None]
    n = len(judged)
    sup = sum(r.verdict == "supported" for r in judged)
    par = sum(r.verdict == "partially_supported" for r in judged)
    unsup = n - sup - par
    claims = [c for r in judged for c in r.claims]
    lenient = (sup + par) / n if n else None
    strict = sup / n if n else None
    missing = stats.dropped
    metrics: dict[str, float | int | bool | None] = {
        "items_judged": n,
        "items_supported": sup,
        "items_partially_supported": par,
        "items_unsupported": unsup,
        "citation_accuracy": lenient,
        "strict_citation_accuracy": strict,
        "target": TARGET_ACCURACY,
        "passed": None if lenient is None else lenient >= TARGET_ACCURACY,
        "strict_passed": None if strict is None else strict >= TARGET_ACCURACY,
        "claims_judged": len(claims),
        "claim_support_rate": (
            sum(c.verdict == "supported" for c in claims) / len(claims) if claims else None
        ),
        "raw_items_before_removal": stats.raw_items,
        "missing_citation_items": missing,
        "final_items_without_citation": final_without_citation,
        "missing_citation_passed": missing == 0 and final_without_citation == 0,
        "judge_errors": sum(r.error is not None for r in records),
        "supported_with_invalid_evidence": sum(r.invalid_evidence for r in judged),
    }
    by_lenient: dict[str, float] = {}
    by_strict: dict[str, float] = {}
    for name in corps:
        rows = [r for r in judged if r.corp_name == name]
        if rows:
            by_strict[name] = sum(r.verdict == "supported" for r in rows) / len(rows)
            by_lenient[name] = sum(r.verdict != "unsupported" for r in rows) / len(rows)
    breakdown = {
        "회사별 citation_accuracy(lenient)": by_lenient,
        "회사별 strict_citation_accuracy": by_strict,
        "제거 사유(제거 전 기준)": {
            "인용 chunk_id 없음": float(stats.dropped_no_chunk_ids),
            "입력에 없는 chunk_id뿐": float(stats.dropped_unknown_ids),
            "제목·설명 비어 있음": float(stats.dropped_empty_text),
        },
    }
    failures = [
        {
            "item_id": r.item_id,
            "title": r.title,
            "verdict": r.verdict or "judge_error",
            "note": next(
                (c.note for c in r.claims if c.verdict != "supported" and c.note), r.error
            ),
        }
        for r in records
        if r.verdict != "supported"
    ]
    return SuiteResult(
        suite="groundedness",
        run_date=today_str(),
        metrics=metrics,
        breakdown=breakdown,
        failures=failures,
        config=config,
        notes=notes,
    )


def run_groundedness_suite(
    llm: LLMClient,
    retriever: ChunkRetriever | None = None,
    *,
    judge_llm: LLMClient | None = None,
    corps: tuple[tuple[str, str], ...] = DEFAULT_CORPS,
    settings: Settings | None = None,
    children_dir: Path | None = None,
) -> tuple[SuiteResult, list[ItemRecord], dict[str, list[str]]]:
    """회사별로 `analyze_risks`를 돌리고 항목을 채점한다.

    회사 1곳이 끝날 때마다 `children_dir`에 중간 결과를 저장한다(중간 실패로 결과를 잃지 않도록).
    `judge_llm`을 주면 채점은 그 클라이언트로 한다(없으면 생성과 같은 `llm`, 기존 동작).
    반환: (SuiteResult, 항목 기록, {item_id: 인용 청크 전문}).
    """
    settings = settings or get_settings()
    judge = judge_llm or llm
    out_dir = children_dir or settings.processed_dir / "eval_children"
    records: list[ItemRecord] = []
    texts: dict[str, list[str]] = {}
    total = DropStats()
    names: list[str] = []
    notes = [
        "judge는 생성과 같은 모델이다(자기 출력 채점 편향 가능). 사람 표본 점검으로 확인한다.",
        "공고 없이(posting=None) 실행했다. relevance_to_job은 평가하지 않았다.",
        "항목은 실행마다 달라질 수 있어(LLM 비결정성) 한 번의 결과다.",
    ]
    final_without_citation = 0
    for corp_name, corp_code in corps:
        trace = analyze_risks_traced(corp_code, corp_name, None, llm=llm, retriever=retriever)
        if not trace.analysis.available:
            notes.append(f"{corp_name}: 색인된 사업보고서가 없어 제외했다")
            continue
        names.append(corp_name)
        _save_json(
            out_dir / f"groundedness_risks_{corp_code}.json",
            {"analysis": trace.analysis.model_dump(), "stats": asdict(trace.stats)},
        )
        for fld in (
            "raw_items",
            "dropped_no_chunk_ids",
            "dropped_unknown_ids",
            "dropped_empty_text",
        ):
            setattr(total, fld, getattr(total, fld) + getattr(trace.stats, fld))
        final_without_citation += sum(
            not it.citations for it in [*trace.analysis.risks, *trace.analysis.business_direction]
        )
        recs, txt = _judge_company(judge, corp_name, corp_code, trace)
        _save_json(
            out_dir / f"groundedness_judged_{corp_code}.json",
            [r.model_dump() for r in recs],
        )
        records += recs
        texts.update(txt)
    if not names:
        raise RuntimeError("색인된 회사가 하나도 없습니다. 먼저 build_index.py로 색인하세요.")
    # 생성·채점 클라이언트가 다르면 둘의 사용량을 합친다(같은 객체면 한 번만).
    counters = {id(u): u for u in (getattr(llm, "usage", None), getattr(judge, "usage", None)) if u}
    config = {
        "corps": names,
        "judge_model": settings.llm_model,
        "generator_model": settings.llm_model,
        "generator_effort": getattr(llm, "effort", None),
        "judge_effort": getattr(judge, "effort", None),
        "judge_prompt": "prompts/shared/judge_groundedness.md",
        "llm_calls": sum(c.calls for c in counters.values()) if counters else None,
        "input_tokens": sum(c.input_tokens for c in counters.values()) if counters else None,
        "output_tokens": sum(c.output_tokens for c in counters.values()) if counters else None,
    }
    result = compute_result(
        records,
        total,
        corps=names,
        config=config,
        notes=notes,
        final_without_citation=final_without_citation,
    )
    return result, records, texts
