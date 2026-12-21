"""핵심 요약: 완성된 브리프 내용만으로 '이 지원에서 꼭 기억할 3가지'를 만든다.

근거 ID는 코드가 붙이고(company, risk:N, dir:N, disc:N, gap:역량명), LLM이 낸 ID는
입력에 있는 것만 남긴다. 근거가 하나도 남지 않은 항목은 버린다.

최근 이슈의 주 근거는 사업보고서의 리스크·사업 방향이다. 공시는 제목만 있어 보조 근거다.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from pydantic import BaseModel

from jobbrief.analysis.amounts import humanize_amounts
from jobbrief.analysis.company import find_untraceable_numbers
from jobbrief.llm.client import LLMClient
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.brief import STRENGTH_LABEL, KeyPoint, KeyPoints
from jobbrief.schemas.company import CompanySnapshot
from jobbrief.schemas.news import NewsDigest
from jobbrief.schemas.posting import PostingAnalysis

logger = logging.getLogger(__name__)

NO_DATA = "(없음)"
REPORT_PREFIXES = ("risk:", "dir:")  # 사업보고서 근거
ISSUE_PREFIXES = (*REPORT_PREFIXES, "disc:")  # 최근 이슈의 근거로 쓸 수 있는 출처


class _RawPoint(BaseModel):
    text: str
    basis: list[str]


class _KeyResponse(BaseModel):
    company: _RawPoint | None = None
    fit: _RawPoint | None = None
    recent_issue: _RawPoint | None = None


@dataclass
class BriefEvidence:
    """프롬프트에 넣을 근거 블록과 유효한 근거 ID."""

    company: str = NO_DATA
    disclosures: str = NO_DATA
    risks: str = NO_DATA
    direction: str = NO_DATA
    gaps: str = NO_DATA
    ids: set[str] = field(default_factory=set)

    @property
    def empty(self) -> bool:
        """근거로 쓸 내용이 하나도 없는지."""
        return not self.ids

    def all_text(self) -> str:
        """숫자 대조에 쓸 전체 입력 텍스트."""
        return "\n".join([self.company, self.disclosures, self.risks, self.direction, self.gaps])


def build_evidence(
    posting: PostingAnalysis,
    company: CompanySnapshot | None,
    news: NewsDigest | None,
    risks: list,
    direction: list,
    gaps: list,
    fit_summary: str,
) -> BriefEvidence:
    """브리프 구성 요소를 ID가 붙은 텍스트 블록으로 만든다(LLM 호출 없음)."""
    ev = BriefEvidence()
    if company and company.available and (company.summary or company.business_overview):
        lines = [f"[company] {company.business_overview} {company.summary}".strip()]
        lines += [f"- 활용 포인트: {p}" for p in company.talking_points]
        ev.company = "\n".join(lines)
        ev.ids.add("company")
    if news and news.disclosures:
        ev.disclosures = "\n".join(
            f"[disc:{i}] {d.rcept_date} {d.report_nm}" for i, d in enumerate(news.disclosures, 1)
        )
        ev.ids.update(f"disc:{i}" for i in range(1, len(news.disclosures) + 1))
    if risks:
        ev.risks = "\n".join(
            f"[risk:{i}] {r.title} — {r.description}" for i, r in enumerate(risks, 1)
        )
        ev.ids.update(f"risk:{i}" for i in range(1, len(risks) + 1))
    if direction:
        ev.direction = "\n".join(
            f"[dir:{i}] {d.title} — {d.description}" for i, d in enumerate(direction, 1)
        )
        ev.ids.update(f"dir:{i}" for i in range(1, len(direction) + 1))
    if gaps:
        lines = [
            f"[gap:{g.requirement}] ({STRENGTH_LABEL[g.strength]}) {g.reasoning}"
            + (f" 보완: {g.suggestion}" if g.suggestion else "")
            for g in gaps
        ]
        if fit_summary:
            lines.append(f"적합도 요약: {fit_summary}")
        ev.gaps = "\n".join(lines)
        ev.ids.update(f"gap:{g.requirement}" for g in gaps)
    return ev


def _clean(
    raw: _RawPoint | None, valid: set[str], name: str, evidence_text: str, *, issue: bool = False
) -> KeyPoint | None:
    """유효한 근거 ID만 남긴다. 근거가 없거나 텍스트가 비면 None."""
    if raw is None or not raw.text.strip():
        return None
    kept = [b for b in dict.fromkeys(b.strip() for b in raw.basis) if b in valid]
    if issue:
        kept = [b for b in kept if b.startswith(ISSUE_PREFIXES)]
    if len(kept) < len(set(raw.basis)):
        logger.warning(
            "핵심 요약(%s)에서 유효하지 않은 근거 ID를 제거했습니다: %s", name, raw.basis
        )
    if not kept:
        logger.warning("핵심 요약(%s)에 유효한 근거가 없어 제거합니다", name)
        return None
    text = humanize_amounts(raw.text.strip())
    for token in find_untraceable_numbers(text, evidence_text):
        logger.warning("핵심 요약(%s)의 숫자가 브리프에서 확인되지 않습니다: %s", name, token)
    return KeyPoint(text=text, basis=kept)


def build_key_points(
    posting: PostingAnalysis,
    evidence: BriefEvidence,
    *,
    llm: LLMClient,
) -> KeyPoints | None:
    """핵심 요약 3가지를 만든다(LLM 1회). 근거로 쓸 내용이 없으면 호출 없이 None."""
    if evidence.empty:
        logger.warning("핵심 요약에 쓸 브리프 내용이 없습니다")
        return None
    prompt = load_prompt(
        "analysis/key_summary.md",
        company_name=posting.company_name,
        job_title=posting.job_title,
        company_block=evidence.company,
        disclosure_block=evidence.disclosures,
        risk_block=evidence.risks,
        direction_block=evidence.direction,
        gap_block=evidence.gaps,
    )
    response = llm.complete_json(prompt.system, prompt.user, _KeyResponse)
    text = evidence.all_text()
    issue = _clean(response.recent_issue, evidence.ids, "recent_issue", text, issue=True)
    return KeyPoints(
        company=_clean(response.company, evidence.ids, "company", text),
        fit=_clean(response.fit, evidence.ids, "fit", text),
        recent_issue=_require_report_basis(issue, evidence.ids),
    )


def _require_report_basis(point: KeyPoint | None, valid: set[str]) -> KeyPoint | None:
    """사업보고서 근거가 있는데 공시 제목만 근거로 든 최근 이슈는 버린다."""
    if point is None or any(b.startswith(REPORT_PREFIXES) for b in point.basis):
        return point
    if not any(i.startswith(REPORT_PREFIXES) for i in valid):
        return point
    logger.warning("최근 이슈가 공시 제목만 근거로 해 제거합니다: %s", point.basis)
    return None
