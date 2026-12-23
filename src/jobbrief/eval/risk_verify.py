"""Phase 18: 근거 검증 노드의 짝 비교 실행(사전 등록 J-3).

회사별로 `analyze_risks`를 한 번 돌려 검증 전(A)을 만들고, 같은 결과에 검증기를 적용해 검증 후(B)를
만든다. judge(기존 E4 judge 그대로)는 A 전체와 B 중 바뀐 항목(`trimmed`)만 채점하고, 바뀌지 않은
항목은 A의 판정을 B와 공유한다. 제거된(`dropped`) 항목은 채점하지 않는다.
다른 모델 judge(J-2 5번)는 같은 `judge_arms`를 저장된 결과에 다른 클라이언트로 돌린다.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from jobbrief.analysis.risk import ChunkRetriever, RiskTrace, analyze_risks_traced
from jobbrief.analysis.verify import ChunkLookup, VerifyResult, item_refs, verify_items
from jobbrief.eval.groundedness import (
    ClaimJudgement,
    ItemRecord,
    ItemVerdict,
    Kind,
    _judge_company,
    item_verdict,
    judge_item,
)
from jobbrief.llm.client import LLMClient, LLMOutputError
from jobbrief.schemas.brief import RemovedSpan, RiskAnalysis, RiskItem
from jobbrief.schemas.report import RetrievedChunk

logger = logging.getLogger(__name__)

_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9\-]+")


class ArmJudgement(BaseModel):
    """한 판본(A 또는 B)의 judge 판정. 판정 없음(judge 오류)이면 `verdict=None`."""

    verdict: ItemVerdict | None = None
    claims: list[ClaimJudgement] = Field(default_factory=list)
    error: str | None = None
    missing_tokens: list[str] = Field(default_factory=list)  # judge와 무관한 코드 지표(J-2 6번)


class PairedItem(BaseModel):
    """항목 하나의 검증 전후 기록. `b`는 제거된 항목이면 None."""

    item_id: str  # {corp_code}:{kind}:{순번}, A의 순번. 사전 등록 항목 단위
    ref: str
    corp_name: str
    kind: Kind
    chunk_ids: list[str]
    action: Literal["keep", "trimmed", "dropped"]
    a_title: str
    a_description: str
    b_description: str | None = None
    removed: list[RemovedSpan] = Field(default_factory=list)
    invalid_spans: int = 0
    reason: str | None = None
    a: ArmJudgement = Field(default_factory=ArmJudgement)
    b: ArmJudgement | None = None


def missing_tokens(text: str, chunk_text: str) -> list[str]:
    """`text`의 숫자·영문 단어 중 `chunk_text`에 없는 것(judge와 무관한 코드 지표).

    숫자는 쉼표를 뗀 형태로, 영문은 대소문자 무시로 비교한다. 단위 환산된 숫자(백만원→억 원)는
    청크와 달라 잡히므로 이 지표는 "후보"이며 판정에 쓰지 않는다.
    """
    haystack = chunk_text.replace(",", "").lower()
    missing: list[str] = []
    for token in _NUMBER_RE.findall(text):
        if token.replace(",", "") not in haystack:
            missing.append(token)
    for token in _LATIN_RE.findall(text):
        if token.lower() not in haystack:
            missing.append(token)
    return missing


def _chunk_text(item: RiskItem, pool: dict[str, RetrievedChunk]) -> str:
    return "\n".join(pool[c.ref].text for c in item.citations if c.ref in pool)


def _b_items(verify: VerifyResult, kind: Kind) -> list[RiskItem]:
    return verify.risks if kind == "risk" else verify.business_direction


def judge_arms(
    judge: LLMClient,
    corp_name: str,
    corp_code: str,
    trace: RiskTrace,
    verify: VerifyResult,
) -> list[PairedItem]:
    """A 전체와 B 중 바뀐 항목을 judge로 채점해 `PairedItem` 목록(A 항목 순서)을 만든다."""
    a_records, _ = _judge_company(judge, corp_name, corp_code, trace)
    by_ref = {
        f"{'r' if r.kind == 'risk' else 'd'}{r.item_id.rsplit(':', 1)[1]}": r for r in a_records
    }
    a_items = dict(item_refs(trace.analysis.risks, trace.analysis.business_direction))
    actions = {v.ref: v for v in verify.verification.items}
    cursor = {"risk": 0, "business_direction": 0}
    paired: list[PairedItem] = []
    for ref, a_item in a_items.items():
        rec: ItemRecord = by_ref[ref]
        rec_v = actions[ref]
        a_arm = ArmJudgement(
            verdict=rec.verdict,
            claims=rec.claims,
            error=rec.error,
            missing_tokens=missing_tokens(
                f"{a_item.title} {a_item.description}", _chunk_text(a_item, trace.pool)
            ),
        )
        item = PairedItem(
            item_id=rec.item_id,
            ref=ref,
            corp_name=corp_name,
            kind=rec.kind,
            chunk_ids=rec.chunk_ids,
            action=rec_v.action,
            a_title=a_item.title,
            a_description=a_item.description,
            removed=rec_v.removed,
            invalid_spans=rec_v.invalid_spans,
            reason=rec_v.reason,
            a=a_arm,
        )
        if rec_v.action != "dropped":
            b_item = _b_items(verify, rec.kind)[cursor[rec.kind]]
            cursor[rec.kind] += 1
            item.b_description = b_item.description
            if rec_v.action == "keep":
                item.b = a_arm.model_copy(deep=True)
            else:
                item.b = _judge_b(judge, corp_name, trace, rec.kind, b_item)
        paired.append(item)
    return paired


def _judge_b(
    judge: LLMClient, corp_name: str, trace: RiskTrace, kind: Kind, b_item: RiskItem
) -> ArmJudgement:
    arm = ArmJudgement(
        missing_tokens=missing_tokens(
            f"{b_item.title} {b_item.description}", _chunk_text(b_item, trace.pool)
        )
    )
    try:
        arm.claims, _ = judge_item(
            judge, corp_name, trace.analysis.report_year, kind, b_item, trace.pool
        )
        arm.verdict = item_verdict(arm.claims)
    except LLMOutputError as exc:
        arm.error = str(exc)[:200]
        logger.error("judge 실패(B): %s (%s)", b_item.title, exc)
    return arm


def _save(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_paired(
    generator: LLMClient,
    verifier: LLMClient,
    judge: LLMClient,
    retriever: ChunkRetriever,
    lookup: ChunkLookup,
    corps: Sequence[tuple[str, str]],
    out_dir: Path,
) -> list[PairedItem]:
    """회사별로 생성(A) → 검증(B) → 채점을 하고 회사 1곳이 끝날 때마다 `out_dir`에 저장한다.

    저장: `groundedness_risks_<코드>.json`(A, E4 저장 형식과 같음), `verified_<코드>.json`(B·기록·
    검증 호출 시간), `paired_<코드>.json`(항목별 전후 판정). 색인된 보고서가 없는 회사는 건너뛴다.
    """
    from dataclasses import asdict

    out: list[PairedItem] = []
    for corp_name, corp_code in corps:
        trace = analyze_risks_traced(corp_code, corp_name, None, llm=generator, retriever=retriever)
        if not trace.analysis.available:
            logger.warning("%s: 색인된 사업보고서가 없어 제외", corp_name)
            continue
        _save(
            out_dir / f"groundedness_risks_{corp_code}.json",
            {"analysis": trace.analysis.model_dump(), "stats": asdict(trace.stats)},
        )
        started = time.perf_counter()
        verify = verify_items(
            corp_name,
            trace.analysis.report_year,
            trace.analysis.risks,
            trace.analysis.business_direction,
            llm=verifier,
            lookup=lookup,
        )
        seconds = round(time.perf_counter() - started, 2)
        b_analysis = RiskAnalysis(
            risks=verify.risks,
            business_direction=verify.business_direction,
            available=True,
            report_year=trace.analysis.report_year,
        )
        _save(
            out_dir / f"verified_{corp_code}.json",
            {
                "analysis": b_analysis.model_dump(),
                "verification": verify.verification.model_dump(),
                "verify_seconds": seconds,
            },
        )
        items = judge_arms(judge, corp_name, corp_code, trace, verify)
        _save(out_dir / f"paired_{corp_code}.json", [i.model_dump() for i in items])
        out += items
    if not out:
        raise RuntimeError("색인된 회사가 하나도 없습니다. 먼저 build_index.py로 색인하세요.")
    return out


def run_dev(
    generator: LLMClient,
    verifier: LLMClient,
    retriever: ChunkRetriever,
    lookup: ChunkLookup,
    corps: Sequence[tuple[str, str]],
    out_dir: Path,
    *,
    reuse_generation: bool = False,
) -> list[dict[str, Any]]:
    """개발용(judge 없음): 개발 회사의 생성(A)과 검증(B)만 하고 삭제 구간을 요약해 돌려준다.

    효과 판정이 아니라 출력 형식·삭제 비율 점검용이다(사전 등록 J-2 2번). `reuse_generation`이면
    저장된 A를 다시 쓰고 검증기만 다시 부른다(프롬프트를 고칠 때 생성 비용을 아끼려는 용도).
    """
    from dataclasses import asdict

    from jobbrief.analysis.risk import RiskTrace

    summary: list[dict[str, Any]] = []
    for corp_name, corp_code in corps:
        saved = out_dir / f"groundedness_risks_{corp_code}.json"
        if reuse_generation and saved.exists():
            data = json.loads(saved.read_text("utf-8"))
            a = RiskAnalysis.model_validate(data["analysis"])
            trace = RiskTrace(analysis=a)
        else:
            trace = analyze_risks_traced(
                corp_code, corp_name, None, llm=generator, retriever=retriever
            )
            if trace.analysis.available:
                _save(
                    saved,
                    {"analysis": trace.analysis.model_dump(), "stats": asdict(trace.stats)},
                )
        analysis = trace.analysis
        if not analysis.available:
            continue
        started = time.perf_counter()
        verify = verify_items(
            corp_name,
            analysis.report_year,
            analysis.risks,
            analysis.business_direction,
            llm=verifier,
            lookup=lookup,
        )
        seconds = round(time.perf_counter() - started, 2)
        _save(
            out_dir / f"dev_verified_{corp_code}.json",
            {"verification": verify.verification.model_dump(), "verify_seconds": seconds},
        )
        summary.append(
            {
                "corp": corp_name,
                "seconds": seconds,
                "items": [v.model_dump() for v in verify.verification.items],
            }
        )
    return summary


def load_saved(
    run_dir: Path, corp_code: str, store: Any
) -> tuple[RiskTrace, VerifyResult, float | None]:
    """`run_paired`가 저장한 A·B·검증 기록을 읽고, 청크 전문은 색인에서 복원한다.

    인용 청크가 색인에 없으면 근거를 복원할 수 없어 예외를 낸다. 세 번째 값은 검증 호출 시간(초).
    """
    from jobbrief.analysis.risk import DropStats
    from jobbrief.schemas.brief import RiskVerification

    a_data = json.loads((run_dir / f"groundedness_risks_{corp_code}.json").read_text("utf-8"))
    b_data = json.loads((run_dir / f"verified_{corp_code}.json").read_text("utf-8"))
    a = RiskAnalysis.model_validate(a_data["analysis"])
    b = RiskAnalysis.model_validate(b_data["analysis"])
    ids = [c.ref for it in (*a.risks, *a.business_direction) for c in it.citations]
    pool = store.chunks_by_id(ids)
    missing = sorted(set(ids) - set(pool))
    if missing:
        raise RuntimeError(f"인용 청크 {len(missing)}개가 색인에 없습니다(예: {missing[:3]})")
    trace = RiskTrace(analysis=a, pool=pool, stats=DropStats(**a_data["stats"]))
    verify = VerifyResult(
        risks=b.risks,
        business_direction=b.business_direction,
        verification=RiskVerification.model_validate(b_data["verification"]),
    )
    return trace, verify, b_data.get("verify_seconds")
