"""갭 분석: 공고 요구 역량 × 내 경험. 근거 ID 검증과 누락 항목 1회 재요청."""

from __future__ import annotations

import json
import logging
from typing import Literal

from pydantic import BaseModel, Field

from jobbrief.analysis.posting import normalize_skill_name, skill_key
from jobbrief.llm.client import LLMClient
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.brief import GapAnalysis, GapItem, RiskAnalysis
from jobbrief.schemas.company import CompanySnapshot
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.posting import PostingAnalysis, Requirement

logger = logging.getLogger(__name__)

GAP_MAX_TOKENS = 8192
NO_CONTEXT = "(회사 정보 없음)"
RETRY_NOTE = (
    "\n\n[추가 지시] 이전 응답에서 아래 requirements가 빠졌습니다. "
    "위 requirements에 있는 항목만 판정하고, fit_summary는 빈 문자열로 두세요."
)


class GapIncompleteError(Exception):
    """재요청 후에도 필수 요구 역량이 갭 결과에 빠진 경우."""


class _RawGap(BaseModel):
    requirement: str
    strength: Literal["strong", "partial", "none"]
    evidence_experience_ids: list[str] = Field(default_factory=list)
    reasoning: str
    suggestion: str | None = None


class _GapResponse(BaseModel):
    gaps: list[_RawGap]
    fit_summary: str


def build_company_context(
    posting: PostingAnalysis,
    snapshot: CompanySnapshot | None = None,
    risks: RiskAnalysis | None = None,
) -> str:
    """갭 분석에 줄 회사 맥락을 코드로 조립한다(LLM 호출 없음)."""
    parts: list[str] = []
    if snapshot and snapshot.available and snapshot.summary:
        parts.append(f"기업 요약: {snapshot.summary}")
    if risks and risks.available:
        if risks.business_direction:
            parts.append("사업 방향: " + "; ".join(i.title for i in risks.business_direction))
        if risks.risks:
            parts.append("주요 리스크: " + "; ".join(i.title for i in risks.risks))
    if posting.keywords:
        parts.append("공고 핵심 키워드: " + ", ".join(posting.keywords))
    return "\n".join(parts) or NO_CONTEXT


def _requirements_json(requirements: list[Requirement]) -> str:
    return json.dumps(
        [
            {
                "name": r.name,
                "required": r.required,
                "category": r.category,
                "evidence_text": r.evidence_text,
            }
            for r in requirements
        ],
        ensure_ascii=False,
    )


def _experiences_json(experiences: list[Experience]) -> str:
    return json.dumps(
        [e.model_dump(exclude={"source_excerpt"}) for e in experiences], ensure_ascii=False
    )


def _clean_gap(raw: _RawGap, valid_ids: set[str]) -> GapItem:
    """존재하지 않는 경험 ID를 제거한다. 근거가 하나도 남지 않으면 none으로 낮춘다."""
    kept: list[str] = []
    for exp_id in raw.evidence_experience_ids:
        if exp_id in valid_ids and exp_id not in kept:
            kept.append(exp_id)
        elif exp_id not in valid_ids:
            logger.warning("존재하지 않는 경험 ID 제거: %r (%s)", exp_id, raw.requirement)
    strength = raw.strength
    if strength != "none" and not kept:
        logger.warning(
            "근거 경험이 없어 '%s' 판정을 none으로 낮춥니다: %s", strength, raw.requirement
        )
        strength = "none"
    if strength == "none":
        kept = []
    return GapItem(
        requirement=raw.requirement,
        strength=strength,
        evidence_experience_ids=kept,
        reasoning=raw.reasoning,
        suggestion=None if strength == "strong" else raw.suggestion,
    )


def _ask(
    llm: LLMClient,
    requirements: list[Requirement],
    experiences: list[Experience],
    company_context: str,
    *,
    retry: bool,
) -> _GapResponse:
    prompt = load_prompt(
        "analysis/gap_analyzer.md",
        requirements_json=_requirements_json(requirements),
        experiences_json=_experiences_json(experiences),
        company_context=company_context,
    )
    user = prompt.user + (RETRY_NOTE if retry else "")
    return llm.complete_json(prompt.system, user, _GapResponse, max_tokens=GAP_MAX_TOKENS)


def analyze_gap(
    posting: PostingAnalysis,
    experiences: list[Experience],
    company_context: str = NO_CONTEXT,
    *,
    llm: LLMClient,
) -> GapAnalysis:
    """요구 역량마다 판정을 낸다(LLM 1회, 누락 시 +1).

    - 경험 DB가 비어 있으면 LLM 없이 전부 `none`.
    - 재요청 후에도 필수 역량이 빠지면 `GapIncompleteError`(우대 역량 누락은 경고만).
    """
    requirements = posting.requirements
    if not experiences:
        logger.warning("경험 DB가 비어 있어 모든 역량을 none으로 둡니다")
        return GapAnalysis(
            gaps=[
                GapItem(requirement=r.name, strength="none", reasoning="등록된 경험이 없습니다.")
                for r in requirements
            ],
            fit_summary="경험 DB가 비어 있어 적합도를 판정할 수 없습니다. 경험을 먼저 추출하세요.",
        )

    valid_ids = {e.id for e in experiences}
    by_key = {skill_key(normalize_skill_name(r.name)): r for r in requirements}
    found: dict[str, GapItem] = {}

    def absorb(response: _GapResponse) -> None:
        for raw in response.gaps:
            key = skill_key(normalize_skill_name(raw.requirement))
            if key not in by_key:
                logger.warning("공고에 없는 역량 항목을 버립니다: %r", raw.requirement)
            elif key not in found:
                item = _clean_gap(raw, valid_ids)
                found[key] = item.model_copy(update={"requirement": by_key[key].name})

    first = _ask(llm, requirements, experiences, company_context, retry=False)
    absorb(first)
    missing = [r for k, r in by_key.items() if k not in found]
    if missing:
        logger.warning(
            "갭 결과에 빠진 역량 %d개를 다시 요청합니다: %s",
            len(missing),
            [r.name for r in missing],
        )
        absorb(_ask(llm, missing, experiences, company_context, retry=True))
        missing = [r for k, r in by_key.items() if k not in found]
    lost_required = [r.name for r in missing if r.required]
    if lost_required:
        raise GapIncompleteError(f"필수 요구 역량이 갭 결과에 없습니다: {lost_required}")
    for r in missing:
        logger.warning("우대 역량이 갭 결과에 없습니다: %s", r.name)

    gaps = [found[k] for k in by_key if k in found]
    return GapAnalysis(gaps=gaps, fit_summary=first.fit_summary.strip())
