"""리스크·사업 방향 항목의 근거 검증(Phase 18): 인용 청크에 없는 구간을 지운다.

검증기(LLM)는 회사당 1회, 항목마다 `keep`/`trim`/`drop`과 지울 구간(설명에 있는 그대로의 부분
문자열)만 돌려준다. 새 문장을 쓰지 않는다: 코드가 구간을 지우고, 지운 결과가 원문의 부분 수열
인지 확인한다. 제목은 고치지 않으므로 제목에 문제가 있으면 항목을 제거한다.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from jobbrief.analysis.risk import format_chunks
from jobbrief.llm.client import LLMClient
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.brief import ItemVerification, RemovedSpan, RiskItem, RiskVerification
from jobbrief.schemas.report import RetrievedChunk

logger = logging.getLogger(__name__)

MIN_DESCRIPTION_CHARS = 20  # 지운 뒤 설명이 이보다 짧으면 항목을 제거한다(사전 등록 J-1)
VERIFY_MAX_TOKENS = 8192
PROMPT_PATH = "analysis/risk_verifier.md"

Problem = Literal["addition", "widening", "subject_swap", "other"]


class ChunkLookup(Protocol):
    """청크 ID로 청크 전문을 읽는 인터페이스(`ReportRetriever` 또는 테스트용 가짜)."""

    def chunks_by_id(self, chunk_ids: Sequence[str]) -> dict[str, RetrievedChunk]:  # noqa: D102
        ...


class _Span(BaseModel):
    field: Literal["title", "description"] = "description"
    text: str
    problem: Problem = "other"


class _Verdict(BaseModel):
    ref: str
    verdict: Literal["keep", "trim", "drop"]
    delete_spans: list[_Span] = Field(default_factory=list)
    reason: str | None = None


class _VerifyResponse(BaseModel):
    items: list[_Verdict]


@dataclass
class VerifyResult:
    """검증 후 항목과 기록. `ran=False`면 입력을 그대로 돌려준 것이다."""

    risks: list[RiskItem]
    business_direction: list[RiskItem]
    verification: RiskVerification = field(default_factory=RiskVerification)


def item_refs(
    risks: Sequence[RiskItem], direction: Sequence[RiskItem]
) -> list[tuple[str, RiskItem]]:
    """항목에 `r1..`(리스크)·`d1..`(사업 방향) 참조 이름을 붙인다. 평가의 항목 순번과 같다."""
    return [
        *((f"r{i}", it) for i, it in enumerate(risks, start=1)),
        *((f"d{i}", it) for i, it in enumerate(direction, start=1)),
    ]


def is_deletion_of(before: str, after: str) -> bool:
    """`after`가 `before`에서 글자를 지우기만 해서 만들 수 있는지(부분 수열) 확인한다."""
    it = iter(before)
    return all(ch in it for ch in after)


def _normalize(text: str) -> str:
    """지운 자리의 겹친 공백을 정리한다(글자를 더하지 않는다)."""
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def delete_spans(text: str, spans: Sequence[_Span]) -> tuple[str, list[RemovedSpan], int]:
    """설명에서 구간을 지운다. 반환: (지운 뒤 글, 실제로 지운 구간, 원문에 없어 무시한 수).

    구간은 차례로 현재 글에서 처음 나오는 곳을 지운다. 빈 구간과 없는 구간은 무시한다.
    """
    removed: list[RemovedSpan] = []
    invalid = 0
    current = text
    for span in spans:
        if not span.text.strip() or span.text not in current:
            invalid += 1
            continue
        current = current.replace(span.text, "", 1)
        removed.append(RemovedSpan(text=span.text, problem=span.problem))
    result = _normalize(current)
    if not is_deletion_of(text, result):  # 방어: 구현상 일어나지 않아야 한다
        raise AssertionError("삭제 결과가 원문의 부분 수열이 아닙니다")
    return result, removed, invalid


def _decide(item: RiskItem, verdict: _Verdict | None) -> tuple[RiskItem | None, ItemVerification]:
    """항목 1개에 검증기의 판정을 적용한다. 반환: (남는 항목 또는 None, 기록). `ref`는 호출부."""
    base = {"title_before": item.title, "description_before": item.description}
    if verdict is None:
        return item, ItemVerification(ref="", action="keep", reason="검증기가 답하지 않음", **base)
    title_spans = [s for s in verdict.delete_spans if s.field == "title" and s.text.strip()]
    if verdict.verdict == "drop" or title_spans:
        reason = verdict.reason or "제목의 핵심 주장이 근거 없음"
        return None, ItemVerification(ref="", action="dropped", reason=reason, **base)
    if verdict.verdict == "keep":
        return item, ItemVerification(ref="", action="keep", reason=verdict.reason, **base)
    spans = [s for s in verdict.delete_spans if s.field == "description"]
    new_desc, removed, invalid = delete_spans(item.description, spans)
    if not removed:  # trim인데 지울 수 있는 구간이 없다
        return item, ItemVerification(
            ref="", action="keep", invalid_spans=invalid, reason=verdict.reason, **base
        )
    if len(new_desc) < MIN_DESCRIPTION_CHARS:
        return None, ItemVerification(
            ref="",
            action="dropped",
            removed=removed,
            invalid_spans=invalid,
            reason=f"지운 뒤 설명이 {MIN_DESCRIPTION_CHARS}자 미만",
            **base,
        )
    return item.model_copy(update={"description": new_desc}), ItemVerification(
        ref="",
        action="trimmed",
        removed=removed,
        invalid_spans=invalid,
        reason=verdict.reason,
        **base,
    )


def verify_items(
    company_name: str,
    report_year: int | None,
    risks: Sequence[RiskItem],
    direction: Sequence[RiskItem],
    *,
    llm: LLMClient,
    lookup: ChunkLookup,
) -> VerifyResult:
    """항목들을 인용 청크와 대조해 근거 없는 구간을 지운다(LLM 1회).

    항목이 없으면 LLM을 부르지 않는다. 호출·검증 실패(`LLMOutputError`)는 호출부가 처리한다.
    """
    refs = item_refs(risks, direction)
    if not refs:
        return VerifyResult(list(risks), list(direction))
    ids = [c.ref for _, it in refs for c in it.citations]
    pool = lookup.chunks_by_id(ids)
    chunk_text = format_chunks([pool[i] for i in dict.fromkeys(ids) if i in pool])
    items_text = "\n\n".join(
        f"[{ref}] 제목: {it.title}\n설명: {it.description}\n인용: "
        + ", ".join(c.ref for c in it.citations)
        for ref, it in refs
    )
    prompt = load_prompt(
        PROMPT_PATH,
        company_name=company_name,
        report_year=report_year if report_year is not None else "(미상)",
        chunks=chunk_text,
        items=items_text,
    )
    response = llm.complete_json(
        prompt.system, prompt.user, _VerifyResponse, max_tokens=VERIFY_MAX_TOKENS
    )
    verdicts = {v.ref: v for v in response.items}
    kept: dict[str, RiskItem] = {}
    records: list[ItemVerification] = []
    for ref, item in refs:
        new_item, record = _decide(item, verdicts.get(ref))
        record = record.model_copy(update={"ref": ref})
        records.append(record)
        if new_item is not None:
            kept[ref] = new_item
    unknown = set(verdicts) - {ref for ref, _ in refs}
    if unknown:
        logger.warning("검증기가 없는 항목 참조를 냈습니다(무시): %s", sorted(unknown))
    return VerifyResult(
        risks=[kept[f"r{i}"] for i in range(1, len(risks) + 1) if f"r{i}" in kept],
        business_direction=[kept[f"d{i}"] for i in range(1, len(direction) + 1) if f"d{i}" in kept],
        verification=RiskVerification(ran=True, items=records),
    )
