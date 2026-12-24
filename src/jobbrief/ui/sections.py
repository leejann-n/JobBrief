"""1면 경제면(회사 한눈에 보기)과 공시 단신. 아직 끝나지 않은 노드면 '분석 중'을 그린다."""

from __future__ import annotations

from html import escape

import streamlit as st

from jobbrief.analysis.company import debt_ratio_note, format_amount, growth_percent
from jobbrief.schemas.company import CompanySnapshot, FinancialYear
from jobbrief.schemas.news import DisclosureItem
from jobbrief.ui.components import citation_list, company_skip_reason, md_safe, no_data
from jobbrief.ui.runner import BriefView

FS_BASIS = {"CFS": "연결", "OFS": "별도"}
TABLE_ROWS = (("매출", "revenue"), ("영업이익", "operating_income"), ("순이익", "net_income"))
RATIO_ROWS = (("영업이익률", "operating_margin"), ("부채비율", "debt_ratio"))
PROFILE_LINE_KEYS = ("대표자", "주소", "설립일")  # 표 위 한 줄에 쓰는 항목(접기에서는 뺀다)


def section_head(kicker: str, title: str) -> None:
    """단 머리: 지면 이름과 제목."""
    st.markdown(
        f'<p class="jb-kicker">{kicker}</p><h3>{title}</h3>', unsafe_allow_html=True, anchors=False
    )


def pending(view: BriefView, text: str = "분석 중…") -> None:
    """아직 채워지지 않은 자리. 실행이 실패했으면 진행 중이 아니라 실패로 적는다."""
    if view.failed:
        st.markdown(
            '<span class="jb-fail">실패 · 이 부분은 만들지 못했습니다.</span>',
            unsafe_allow_html=True,
        )
        return
    st.caption(f"진행 중 · {text}")


def _unit(years: list[FinancialYear]) -> tuple[str, int]:
    peak = max(
        (abs(v) for y in years for _, key in TABLE_ROWS if (v := getattr(y, key))), default=0
    )
    return ("조원", 10**12) if peak >= 10**13 else ("억원", 10**8)


def _cell(won: int | None, unit: str, divisor: int) -> str:
    """표 머리의 단위로 쓴 금액. 그 단위에서 0으로 뭉개지면 원래 표기를 쓴다."""
    if won is None:
        return "데이터 없음"
    text = f"{won / divisor:,.2f}" if unit == "조원" else f"{won / divisor:,.0f}"
    return format_amount(won) if won and not float(text.replace(",", "")) else text


def financial_table_html(financials: list[FinancialYear]) -> str:
    """연도 오름차순 표(금액 3행과 비율 2행). 전년비는 금액 행만. 숫자는 코드가 계산한다."""
    years = sorted(financials, key=lambda f: f.year)
    unit, divisor = _unit(years)
    head = "".join(f'<th scope="col">{y.year}</th>' for y in years)
    rows = []
    for label, key in TABLE_ROWS:
        cells = "".join(f"<td>{_cell(getattr(y, key), unit, divisor)}</td>" for y in years)
        growth = (
            growth_percent(getattr(years[-1], key), getattr(years[-2], key))
            if len(years) > 1
            else None
        )
        change = "산출 불가" if growth is None else f"{growth:+.1f}%"
        rows.append(f'<tr><th scope="row">{label}</th>{cells}<td class="jb-yoy">{change}</td></tr>')
    for label, key in RATIO_ROWS:
        values = [getattr(y, key) for y in years]
        cells = "".join(
            "<td>데이터 없음</td>" if v is None else f"<td>{v:.1f}%</td>" for v in values
        )
        rows.append(f'<tr><th scope="row">{label}</th>{cells}<td class="jb-yoy">–</td></tr>')
    return (
        f'<table class="jb-fin"><thead><tr><th scope="col">단위 {unit}</th>{head}'
        f'<th scope="col">전년비</th></tr></thead><tbody>{"".join(rows)}</tbody></table>'
    )


def _profile_line(profile: dict[str, str | None]) -> str:
    parts = []
    if ceo := profile.get("대표자"):
        parts.append(f"대표 {ceo}")
    if address := profile.get("주소"):
        parts.append(address)
    if founded := (profile.get("설립일") or "")[:4]:
        parts.append(f"{founded}년 설립")
    return " · ".join(parts)


def _company_fold(c: CompanySnapshot) -> None:
    """시안에 없는 내용: 남은 기업개황, 사업 설명, 실적 해석, 활용 포인트."""
    with st.expander("회사 설명 더 보기"):
        rest = [f"**{k}** {v}" for k, v in c.profile.items() if v and k not in PROFILE_LINE_KEYS]
        if rest:
            st.markdown("  \n".join(rest))
        if c.business_overview:
            st.markdown(md_safe(c.business_overview))
            citation_list(c.overview_citations[:2])
        if c.summary:
            st.markdown(md_safe(c.summary))
        if c.talking_points:
            st.markdown("**활용 포인트**")
            st.markdown("\n".join(f"- {md_safe(p)}" for p in c.talking_points))


def render_company(view: BriefView) -> None:
    """경제면: 회사 한 줄 소개와 3개년 표. 나머지는 접기."""
    section_head("경제면", "회사 한눈에 보기")
    if not view.ready("company"):
        return pending(view)
    c = view.company
    if not view.data_availability["dart"] or c is None:
        return no_data(company_skip_reason(view) or "회사 정보가 없습니다.")
    if not c.available:
        return no_data(
            company_skip_reason(view)
            or view.errors.get("company_snapshot")
            or "재무 데이터가 적재되어 있지 않습니다."
        )
    basis = FS_BASIS.get(c.fs_basis or "", "")
    note = debt_ratio_note(c)
    note_html = f'<p class="jb-footnote">{escape(note)}</p>' if note else ""
    st.markdown(
        f'<p class="jb-profile">{escape(_profile_line(c.profile))}</p>'
        f'<div class="jb-fin-wrap">{financial_table_html(c.financials)}</div>'
        f"{note_html}"
        f'<p class="jb-footnote">자료: DART 사업보고서 {basis}재무제표. '
        "숫자와 전년비는 코드가 계산하며 LLM은 숫자를 만들지 않습니다.</p>",
        unsafe_allow_html=True,
    )
    _company_fold(c)


def _brief_item(d: DisclosureItem) -> str:
    return (
        f'<li><a href="{escape(d.url)}" target="_blank" rel="noopener">{escape(d.report_nm)}</a>'
        f"<span>{d.rcept_date:%m.%d}</span></li>"
    )


def render_news(view: BriefView) -> None:
    """공시 단신: 최근 DART 공시 제목(그대로)과 접수일, 2열."""
    kicker = '<p class="jb-kicker">공시 단신 · 요즘 이 회사는</p>'
    news = view.news
    listed = bool(news and news.disclosures) and "news_digest" not in view.errors
    note = (
        f"<span>DART 공시 제목 그대로 · 최신순 · 최근 {news.requested_days}일</span>"
        if news and listed
        else ""
    )
    st.markdown(f'<div class="jb-brief-head">{kicker}{note}</div>', unsafe_allow_html=True)
    if not view.ready("news"):
        return pending(view)
    if "news_digest" in view.errors:
        return no_data(f"최근 공시를 가져오지 못했습니다({view.errors['news_digest']}).")
    if news and news.disclosures:
        items = "".join(_brief_item(d) for d in news.disclosures)
        st.markdown(f'<ul class="jb-briefs">{items}</ul>', unsafe_allow_html=True)
        return None
    if news and news.topics:  # 예전에 저장한 브리프의 공시 요약
        for topic in news.topics:
            with st.container(border=True):
                st.markdown(f"**{topic.headline}**")
                st.markdown(topic.summary)
                citation_list(topic.citations[:5])
        return None
    if view.corp_code is None:
        return no_data("DART에서 회사를 특정하지 못해 공시를 조회하지 않았습니다.")
    days = f"최근 {news.requested_days}일 " if news else ""
    return no_data(f"{days}공시가 없습니다.")
