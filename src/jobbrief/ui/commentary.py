"""1면 해설(리스크와 사업 방향)과 칼럼(나와의 거리). 시안에 없는 내용은 단 아래 접기."""

from __future__ import annotations

from html import escape

import streamlit as st

from jobbrief.analysis.risk import order_risks
from jobbrief.graph.experience_names import DELETED, name_experiences
from jobbrief.graph.render import STRENGTH_LABEL, deadline_text
from jobbrief.schemas.brief import GapItem, RiskItem
from jobbrief.ui.components import (
    citation_markdown,
    company_missing_reason,
    excerpt,
    md_safe,
    no_data,
)
from jobbrief.ui.notice import notice
from jobbrief.ui.page_notes import evidence_ids, page_notes, sup_html, visible_items
from jobbrief.ui.runner import BriefView
from jobbrief.ui.sections import pending, section_head
from jobbrief.ui.state import experience_names

FILLED_BOXES = {"strong": 3, "partial": 2, "none": 0}  # 판정 → 눈금에서 채운 칸 수


def _line(text: str) -> str:
    return escape(" ".join(text.split()))


def _article(label: str, item: RiskItem, numbers: list[int]) -> str:
    return (
        f'<article class="jb-article"><span>{label}</span><h4>{_line(item.title)}</h4>'
        f"<p>{_line(item.description)}{sup_html(numbers)}</p></article>"
    )


def _sources_of(item: RiskItem) -> None:
    """직무 연결 문장과 인용 원문."""
    if item.relevance_to_job:
        st.markdown(f"직무 연결: {md_safe(item.relevance_to_job)}")
    for c in item.citations:
        st.markdown(f"- {citation_markdown(c)}")
        if quote := excerpt(c.snippet or ""):
            st.caption(f"인용 경로: {c.title}")
            st.markdown(f"> {md_safe(quote)}")


def _risk_folds(view: BriefView, shown: list[RiskItem]) -> None:
    """위에 보인 항목의 근거와, 보이지 않은 항목을 따로 접는다."""
    with st.expander("직무 연결·인용 원문 보기"):
        for item in shown:
            st.markdown(f"**{item.title}**")
            _sources_of(item)
    rest = [i for i in [*order_risks(view.risks), *view.business_direction] if i not in shown]
    if rest:
        with st.expander(f"나머지 {len(rest)}건"):
            for item in rest:
                st.markdown(f"**{item.title}**")
                st.markdown(md_safe(item.description))
                _sources_of(item)


def render_risks(view: BriefView) -> None:
    """해설: 리스크와 사업 방향 기사(각주 번호)."""
    section_head("해설", "리스크와 사업 방향")
    if not view.ready("risks"):
        return pending(view)
    if not view.risk_available:
        reason = (
            company_missing_reason(view)
            or view.errors.get("risk_analysis")
            or "사업보고서가 색인되어 있지 않습니다."
        )
        return no_data(reason)
    st.caption(f"{view.report_year} 사업보고서 기준" if view.report_year else "사업보고서 기준")
    risks, directions = visible_items(view)
    notes = page_notes(view)
    articles = [_article("리스크", i, n) for i, n in zip(risks, notes.risks, strict=True)]
    articles += [
        _article("사업 방향", i, n) for i, n in zip(directions, notes.directions, strict=True)
    ]
    if articles:
        st.markdown("".join(articles), unsafe_allow_html=True, anchors=False)
        _risk_folds(view, [*risks, *directions])
    else:
        no_data("리스크·사업 방향 항목이 없습니다.")


def _gap_row(gap: GapItem) -> str:
    label, filled = STRENGTH_LABEL[gap.strength], FILLED_BOXES[gap.strength]
    boxes = '<i class="on"></i>' * filled + "<i></i>" * (3 - filled)
    return (
        f'<li class="jb-{gap.strength}"><span>{_line(gap.requirement)}</span>'
        f'<span class="jb-mark"><span aria-hidden="true">{boxes}</span>'
        f"<strong>{label}</strong></span></li>"
    )


def _count_line(gaps: list[GapItem]) -> str:
    counts = {k: sum(g.strength == k for g in gaps) for k in STRENGTH_LABEL}
    return (
        f"요구 역량 {len(gaps)}개 중 <strong>{counts['strong']}개 충족</strong> · "
        f"{counts['partial']}개 일부 · {counts['none']}개 부족"
    )


def _evidence_line(view: BriefView) -> str:
    ids = evidence_ids(view)
    if not ids:
        return ""
    titles = experience_names()
    names = ", ".join(titles.get(i) or DELETED for i in ids)
    sup = sup_html(page_notes(view).gap)
    return f'<p class="jb-footnote">근거: 내 경험 DB의 {escape(names)}.{sup}</p>'


def _gap_fold(view: BriefView) -> None:
    p = view.posting
    required = {r.name: r.required for r in p.requirements} if p else {}
    with st.expander("판단 근거와 보완 방법"):
        if p:
            deadline = f" · 마감: {deadline_text(p.deadline)}" if p.deadline else ""
            st.markdown(f"**{p.company_name} / {p.job_title}**{deadline}")
            if p.keywords:
                st.markdown("핵심 키워드: " + ", ".join(p.keywords))
        titles = experience_names()
        for g in view.gaps:
            kind = "필수" if required.get(g.requirement, True) else "우대"
            ids = name_experiences(", ".join(g.evidence_experience_ids) or "-", titles)
            st.markdown(f"**{g.requirement}** · {kind} · 근거 경험: {ids}")
            st.markdown(md_safe(g.reasoning))
            if g.suggestion:
                st.markdown(f"보완 방법: {md_safe(g.suggestion)}")


def _fit_box(summary: str | None) -> str:
    if not summary:
        return ""
    return f'<div class="jb-fit"><b>적합도 요약</b><p>{_line(summary)}</p></div>'


def render_gap(view: BriefView) -> None:
    """칼럼: 요구 역량별 충족 정도."""
    section_head("칼럼", "나와의 거리")
    if view.posting is None:
        return pending(view, "공고를 분석하는 중…")
    if not view.ready("gap"):
        return pending(view, "내 경험과 비교하는 중…")
    if not view.gaps:
        return no_data(view.errors.get("gap_analysis") or "갭 분석 결과가 없습니다.")
    if not view.experiences_loaded:
        notice(
            "warning",
            "경험 DB가 비어 있어 모든 역량이 '부족'으로 표시됩니다. '내 경험' 탭에서 경험을 "
            "추가하세요.",
        )
    rows = "".join(_gap_row(g) for g in view.gaps)
    st.markdown(
        f'<p class="jb-profile">{_count_line(view.gaps)}</p><ul class="jb-gaps">{rows}</ul>'
        f"{_evidence_line(view)}{_fit_box(view.fit_summary)}",
        unsafe_allow_html=True,
    )
    _gap_fold(view)
