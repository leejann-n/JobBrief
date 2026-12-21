"""사업보고서 기반 리스크·사업 방향 분석. LLM이 고른 chunk_id만 인용으로 변환한다."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from pydantic import BaseModel

from jobbrief.analysis.amounts import humanize_amounts
from jobbrief.llm.client import LLMClient
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.brief import RiskAnalysis, RiskItem
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.posting import PostingAnalysis
from jobbrief.schemas.report import RetrievedChunk

logger = logging.getLogger(__name__)

MAX_RISK_CHUNKS = 20
MAX_DIRECTION_CHUNKS = 10
RISK_MAX_TOKENS = 8192
UNSPECIFIED = "(미지정)"


class ChunkRetriever(Protocol):
    """검색기 인터페이스(`ReportRetriever` 또는 테스트용 가짜)."""

    def retrieve_risks(self, corp_code: str) -> list[RetrievedChunk]: ...  # noqa: D102

    def retrieve_direction(self, corp_code: str) -> list[RetrievedChunk]: ...  # noqa: D102


class _RawItem(BaseModel):
    title: str
    description: str
    relevance_to_job: str | None = None
    category: Literal["business", "financial"] = "business"
    chunk_ids: list[str]


class _RiskResponse(BaseModel):
    risks: list[_RawItem]
    business_direction: list[_RawItem]


@dataclass
class DropStats:
    """제거되기 전 기준의 항목 집계(평가용). 제품 동작에는 영향이 없다."""

    raw_items: int = 0
    dropped_no_chunk_ids: int = 0  # 모델이 chunk_id를 하나도 내지 않음
    dropped_unknown_ids: int = 0  # chunk_id를 냈지만 입력에 없는 것뿐
    dropped_empty_text: int = 0  # 제목 또는 설명이 비어 있음

    @property
    def dropped(self) -> int:
        """제거된 항목 수."""
        return self.dropped_no_chunk_ids + self.dropped_unknown_ids + self.dropped_empty_text


@dataclass
class RiskTrace:
    """`analyze_risks_traced`의 결과: 분석 결과와 평가에 필요한 부가 정보."""

    analysis: RiskAnalysis
    pool: dict[str, RetrievedChunk] = field(default_factory=dict)  # LLM에 준 청크 전문
    stats: DropStats = field(default_factory=DropStats)


def _top(chunks: Sequence[RetrievedChunk], limit: int) -> list[RetrievedChunk]:
    return sorted(chunks, key=lambda c: c.score, reverse=True)[:limit]


def format_chunks(chunks: Sequence[RetrievedChunk]) -> str:
    """`[chunk_id] (섹션 경로) 본문` 형식. 비어 있으면 '(없음)'."""
    if not chunks:
        return "(없음)"
    return "\n\n".join(f"[{c.chunk_id}] ({c.location}) {c.text.strip()}" for c in chunks)


def _items(
    raw_items: Sequence[_RawItem],
    pool: dict[str, RetrievedChunk],
    *,
    with_relevance: bool,
    stats: DropStats | None = None,
) -> list[RiskItem]:
    """chunk_id를 Citation으로 바꾼다. 입력에 없는 id는 버리고, 인용이 없는 항목은 제거한다."""
    out: list[RiskItem] = []
    stats = stats if stats is not None else DropStats()
    for raw in raw_items:
        stats.raw_items += 1
        citations: list[Citation] = []
        seen: set[str] = set()
        for chunk_id in raw.chunk_ids:
            if chunk_id in seen:
                continue
            seen.add(chunk_id)
            chunk = pool.get(chunk_id)
            if chunk is None:
                logger.warning("LLM이 입력에 없는 chunk_id를 냈습니다: %r", chunk_id)
                continue
            citations.append(chunk.to_citation())
        if not citations or not raw.title.strip() or not raw.description.strip():
            logger.warning("인용이 없거나 비어 있는 항목을 제거했습니다: %r", raw.title)
            if not raw.chunk_ids:
                stats.dropped_no_chunk_ids += 1
            elif not citations:
                stats.dropped_unknown_ids += 1
            else:
                stats.dropped_empty_text += 1
            continue
        out.append(
            RiskItem(
                title=humanize_amounts(raw.title.strip()),
                description=humanize_amounts(raw.description.strip()),
                relevance_to_job=(
                    humanize_amounts(raw.relevance_to_job) if raw.relevance_to_job else None
                )
                if with_relevance
                else None,
                category=raw.category,
                citations=citations,
            )
        )
    return out


def order_risks(items: list[RiskItem]) -> list[RiskItem]:
    """사업위험(시장·가격·경쟁·수요·규제)을 앞에, 재무위험(환율·유동성)을 뒤에 둔다. 안정 정렬."""
    return sorted(items, key=lambda item: item.category == "financial")


def analyze_risks(
    corp_code: str,
    company_name: str,
    posting: PostingAnalysis | None = None,
    *,
    llm: LLMClient,
    retriever: ChunkRetriever | None = None,
) -> RiskAnalysis:
    """사업보고서에서 리스크와 사업 방향을 뽑는다(LLM 1회).

    색인된 보고서가 없으면 LLM 호출 없이 `available=False`.
    """
    return analyze_risks_traced(
        corp_code, company_name, posting, llm=llm, retriever=retriever
    ).analysis


def analyze_risks_traced(
    corp_code: str,
    company_name: str,
    posting: PostingAnalysis | None = None,
    *,
    llm: LLMClient,
    retriever: ChunkRetriever | None = None,
) -> RiskTrace:
    """`analyze_risks`와 같은 일을 하면서 청크 전문과 제거 전 항목 수도 돌려준다(평가용)."""
    if retriever is None:
        from jobbrief.rag.retriever import default_retriever

        retriever = default_retriever()
    risk_chunks = _top(retriever.retrieve_risks(corp_code), MAX_RISK_CHUNKS)
    taken = {c.chunk_id for c in risk_chunks}
    direction_chunks = _top(
        [c for c in retriever.retrieve_direction(corp_code) if c.chunk_id not in taken],
        MAX_DIRECTION_CHUNKS,
    )
    if not risk_chunks and not direction_chunks:
        logger.warning("색인된 사업보고서가 없습니다: %s(%s)", company_name, corp_code)
        return RiskTrace(analysis=RiskAnalysis(available=False))

    all_chunks = [*risk_chunks, *direction_chunks]
    report_year = Counter(c.bsns_year for c in all_chunks).most_common(1)[0][0]
    prompt = load_prompt(
        "analysis/risk_analyzer.md",
        company_name=company_name,
        report_year=report_year,
        job_title=posting.job_title if posting else UNSPECIFIED,
        responsibilities=("; ".join(posting.responsibilities) if posting else "") or UNSPECIFIED,
        risk_chunks=format_chunks(risk_chunks),
        direction_chunks=format_chunks(direction_chunks),
    )
    response = llm.complete_json(
        prompt.system, prompt.user, _RiskResponse, max_tokens=RISK_MAX_TOKENS
    )
    pool = {c.chunk_id: c for c in all_chunks}
    with_relevance = posting is not None
    stats = DropStats()
    risks = _items(response.risks, pool, with_relevance=with_relevance, stats=stats)
    direction = _items(
        response.business_direction, pool, with_relevance=with_relevance, stats=stats
    )
    analysis = RiskAnalysis(
        risks=order_risks(risks),
        business_direction=direction,
        available=True,
        report_year=report_year,
    )
    return RiskTrace(analysis=analysis, pool=pool, stats=stats)
