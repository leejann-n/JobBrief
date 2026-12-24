"""JobBrief → 마크다운. PRD 4장 섹션 순서, 인용은 각주 링크."""

from __future__ import annotations

import logging
import re

from jobbrief.analysis.amounts import find_raw_amounts
from jobbrief.analysis.company import debt_ratio_note, format_financials_table
from jobbrief.analysis.risk import order_risks
from jobbrief.graph.experience_names import (
    experience_titles,
    name_experiences,
    with_experience_titles,
)
from jobbrief.graph.footnotes import (
    MAX_MARKS,
    Footnotes,
    basis_sources,
    citation_note,
    footnote_lines,
    marks,
)
from jobbrief.schemas.brief import STRENGTH_LABEL, JobBrief, KeyPoint, RiskItem
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.experience import Experience

NO_DATA = "데이터 없음"

logger = logging.getLogger(__name__)


def deadline_text(deadline: str) -> str:
    """ "마감:" 뒤에 붙일 말. 공고의 "채용시 마감" → "채용 시"."""
    text = " ".join(deadline.split())
    text = re.sub(r"^마감\s*[:：]?\s*", "", text)
    text = re.sub(r"\s*(?:마감|까지)$", "", text)
    return re.sub(r"채용\s*시", "채용 시", text) or deadline


def _mark(notes: Footnotes, citations: list[Citation]) -> str:
    """인용 목록을 `[^1][^2][^3] 외 N건` 표기로 바꾼다(각주는 최대 3개만, JSON에는 전체)."""
    text = marks(notes.add([citation_note(c) for c in citations[:MAX_MARKS]]))
    hidden = len(citations) - MAX_MARKS
    return text + (f" 외 {hidden}건" if hidden > 0 else "")


def _cell(text: str) -> str:
    return " ".join(text.replace("|", "/").split())


def _risk_lines(items: list[RiskItem], notes: Footnotes) -> list[str]:
    lines: list[str] = []
    for item in items:
        lines.append(f"- **{item.title}** {_mark(notes, item.citations)}")
        lines.append(f"  {item.description}")
        if item.relevance_to_job:
            lines.append(f"  - 직무 연결: {item.relevance_to_job}")
    return lines


def _key_point_lines(
    brief: JobBrief,
    title: str,
    point: KeyPoint | None,
    why_empty: str,
    notes: Footnotes,
    *,
    prefix: bool = True,
) -> list[str]:
    if point is None:
        reason = f"{NO_DATA}: {why_empty}" if prefix else why_empty
        return [f"- **{title}**: {reason}"]
    sources = [note for b in point.basis for note in basis_sources(brief, b)]
    refs = marks(notes.add(sources))
    return [f"- **{title}**: {point.text}" + (f" {refs}" if refs else "")]


def _section_key_points(brief: JobBrief, notes: Footnotes) -> list[str]:
    out = ["## 핵심 요약 — 이 지원에서 꼭 기억할 3가지", ""]
    kp = brief.key_points
    if kp is None:
        reason = brief.errors.get("key_summary") or "요약할 브리프 내용이 부족합니다."
        return out + [f"{NO_DATA}: {reason}", ""]
    out += _key_point_lines(
        brief, "회사 상황", kp.company, "회사 정보가 없습니다.", notes, prefix=False
    )
    out += _key_point_lines(brief, "내 강점·약점", kp.fit, "갭 분석 결과가 없습니다.", notes)
    out += _key_point_lines(
        brief,
        "면접에서 쓸 최근 이슈",
        kp.recent_issue,
        "근거가 되는 리스크·사업 방향·공시가 없습니다.",
        notes,
        prefix=False,
    )
    return out + [""]


def _section_company(brief: JobBrief, notes: Footnotes) -> list[str]:
    out = ["## 1. 회사 한눈에 보기", ""]
    c = brief.company
    if not brief.data_availability.get("dart", False):
        out.append(
            f"{NO_DATA}: DART에서 회사를 찾지 못했습니다(비상장 등) 또는 선택하지 않았습니다."
        )
    elif not c.available:
        reason = brief.errors.get("company_snapshot") or "재무 데이터가 적재되어 있지 않습니다."
        out.append(f"{NO_DATA}: {reason}")
    else:
        if c.business_overview:
            out += [f"{c.business_overview} {_mark(notes, c.overview_citations)}", ""]
        out.append(c.summary)
        out += ["", format_financials_table(c.financials)]
        basis = {"CFS": "연결", "OFS": "별도"}.get(c.fs_basis or "", "")
        out.append(f"\n(기준: {basis}재무제표, 금액은 사업보고서 기준)")
        if note := debt_ratio_note(c):
            out.append(f"\n※ {note}")
        if c.talking_points:
            out += ["", "**활용 포인트**", *[f"- {p}" for p in c.talking_points]]
    return out + [""]


def _section_news(brief: JobBrief, notes: Footnotes) -> list[str]:
    out = ["## 2. 요즘 이 회사는", ""]
    news = brief.news
    if "news_digest" in brief.errors:
        out.append(f"{NO_DATA}: 최근 공시를 가져오지 못했습니다({brief.errors['news_digest']}).")
    elif news.disclosures:
        out += [f"*최근 {news.requested_days}일 DART 공시*", ""]
        out += [f"- {d.rcept_date} [{d.report_nm}]({d.url})" for d in news.disclosures]
    elif news.topics:  # 예전에 저장한 브리프의 공시 요약
        for topic in news.topics:
            out.append(f"- **{topic.headline}** {_mark(notes, topic.citations)}")
            out.append(f"  {topic.summary}")
    elif not brief.data_availability.get("dart", False):
        out.append(f"{NO_DATA}: DART에서 회사를 특정하지 못해 공시를 조회하지 않았습니다.")
    else:
        out.append(f"{NO_DATA}: 최근 {news.requested_days}일 공시가 없습니다.")
    return out + [""]


def _section_risks(brief: JobBrief, notes: Footnotes) -> list[str]:
    out = ["## 3. 리스크와 사업 방향", ""]
    if not brief.data_availability.get("report", False):
        why = brief.errors.get("risk_analysis") or (
            "색인된 사업보고서가 없습니다(비상장이거나 적재하지 않음)."
        )
        return out + [f"{NO_DATA}: {why}", ""]
    year = f"{brief.report_year} 사업보고서 기준" if brief.report_year else "사업보고서 기준"
    out += [f"*{year}*", "", "### 리스크", ""]
    out += _risk_lines(order_risks(brief.risks), notes) or [NO_DATA]
    out += ["", "### 사업 방향", ""]
    out += _risk_lines(brief.business_direction, notes) or [NO_DATA]
    return out + [""]


def _section_gap(brief: JobBrief, titles: dict[str, str] | None) -> list[str]:
    p = brief.posting
    out = ["## 4. 공고 분석과 내 갭", ""]
    out.append(f"- 회사/직무: {p.company_name} / {p.job_title}")
    if p.deadline:
        out.append(f"- 마감: {deadline_text(p.deadline)}")
    if p.responsibilities:
        out.append("- 주요 업무: " + "; ".join(p.responsibilities))
    if p.keywords:
        out.append("- 핵심 키워드: " + ", ".join(p.keywords))
    for q in p.essay_questions:
        limit = f" ({q.char_limit}자)" if q.char_limit else ""
        out.append(f"- 자소서 문항 {q.id}{limit}: {q.text}")
    out.append("")
    if not brief.gaps:
        reason = brief.errors.get("gap_analysis") or "갭 분석 결과가 없습니다."
        return out + [f"{NO_DATA}: {reason}", ""]
    if not brief.data_availability.get("experiences", False):
        out += ["> 경험 DB가 비어 있어 모든 역량이 '부족'으로 표시됩니다.", ""]
    required = {r.name: r.required for r in p.requirements}
    out += ["| 요구 역량 | 구분 | 판정 | 근거 경험 |", "|---|---|---|---|"]
    for g in brief.gaps:
        kind = "필수" if required.get(g.requirement, True) else "우대"
        ids = ", ".join(g.evidence_experience_ids) or "-"
        if titles is not None:
            ids = name_experiences(ids, titles)
        out.append(f"| {_cell(g.requirement)} | {kind} | {STRENGTH_LABEL[g.strength]} | {ids} |")
    out.append("")
    for g in brief.gaps:
        out.append(f"- **{g.requirement}** ({STRENGTH_LABEL[g.strength]}): {g.reasoning}")
        if g.suggestion:
            out.append(f"  - 보완: {g.suggestion}")
    if brief.fit_summary:
        out += ["", "**적합도 요약**", "", brief.fit_summary]
    return out + [""]


def render_markdown(brief: JobBrief, experiences: list[Experience] | None = None) -> str:
    """브리프를 마크다운으로. 데이터 없는 섹션은 이유를 한 줄로 적는다.

    `experiences`를 주면 글 속 경험 ID를 제목으로 적는다.
    """
    titles = None if experiences is None else experience_titles(experiences)
    if titles is not None:
        brief = with_experience_titles(brief, titles)
    notes = Footnotes(titles)
    p = brief.posting
    header = [
        f"# {p.company_name} — {p.job_title} 지원 브리프",
        "",
        f"생성: {brief.created_at:%Y-%m-%d %H:%M}",
        "",
    ]
    body = [
        *_section_key_points(brief, notes),
        *_section_company(brief, notes),
        *_section_news(brief, notes),
        *_section_risks(brief, notes),
        *_section_gap(brief, titles),
    ]
    for raw in find_raw_amounts("\n".join(body)):
        logger.warning("읽기 어려운 금액 표기가 남아 있습니다: %s", raw)
    footer: list[str] = []
    if brief.errors:
        footer += ["## 생성 중 문제", ""]
        footer += [f"- {node}: {msg}" for node, msg in brief.errors.items()]
        footer.append("")
    if notes.items:
        footer += ["## 출처", "", *footnote_lines(notes), ""]
    return "\n".join([*header, *body, *footer])
