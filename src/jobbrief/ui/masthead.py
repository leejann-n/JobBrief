"""신문 머리: 날짜·회사·마감 줄, 제호, "오늘의 지면"·"취재 기준" 상자, AI 안내 문구."""

from __future__ import annotations

import re
from datetime import date
from html import escape

import streamlit as st

from jobbrief.config import get_settings
from jobbrief.graph.render import deadline_text
from jobbrief.schemas.brief import JobBrief
from jobbrief.ui.state import current_brief

TAGLINE = "공고 하나로 읽는 지원 준비 조간 · 분석 지면에는 출처가 붙습니다"
PAGES = ("1면 분석 · 2면 서류 준비", "3면 면접 준비 · 4면 내 경험")
DEMO_TEXT = "가상 공고 · 예시 화면"
DEMO_MODE_TEXT = "데모 모드 · 가상 공고 · 예시 화면"  # DEMO_MODE에서는 끌 수 없는 고정 표시
AI_NOTICE = (
    "이 지면의 문장은 AI가 작성했으며 틀릴 수 있습니다. 출처를 눌러 원문을 확인하세요. "
    "자기소개서는 대신 써 드리지 않습니다."
)
_WEEKDAYS = "월화수목금토일"


def d_day_label(deadline: str | None, today: date) -> str | None:
    """마감일 문자열을 "마감 D-n"으로. 날짜가 아니면 그대로, 없으면 None."""
    if not deadline:
        return None
    try:
        days = (date.fromisoformat(deadline) - today).days
    except ValueError:
        return f"마감: {deadline_text(deadline)}"
    if days < 0:
        return "마감 지남"
    return "마감 D-DAY" if days == 0 else f"마감 D-{days}"


def dateline(day: date) -> str:
    """ "2026년 12월 17일 목요일" 표기."""
    return f"{day.year}년 {day.month}월 {day.day}일 {_WEEKDAYS[day.weekday()]}요일"


def _latest_report_date(brief: JobBrief) -> str | None:
    """인용된 사업보고서의 가장 최근 공시일(YYYY.MM.DD)."""
    citations = list(brief.company.overview_citations)
    for item in [*brief.risks, *brief.business_direction]:
        citations.extend(item.citations)
    days = [
        re.sub(r"\D", "", c.date or "") for c in citations if c.source_type == "business_report"
    ]
    latest = max((d for d in days if len(d) == 8), default=None)
    return f"{latest[:4]}.{latest[4:6]}.{latest[6:]}" if latest else None


def coverage_lines(brief: JobBrief | None) -> list[str]:
    """ "취재 기준" 상자: 사업보고서 공시일과 공시 조회 기간."""
    if brief is None:
        return ["브리프를 만들면 표시됩니다"]
    lines = []
    if filed := _latest_report_date(brief):
        lines.append(f"사업보고서 {filed} 공시")
    if brief.data_availability.get("dart", True):
        lines.append(f"공시 목록 최근 {brief.news.requested_days}일")
    return lines or ["DART 자료 없음"]


def _box(title: str, lines: list[str] | tuple[str, ...]) -> str:
    body = "<br>".join(escape(line) for line in lines)
    return f'<div class="jb-box"><b>{title}</b>{body}</div>'


def masthead_html(
    brief: JobBrief | None, *, today: date, demo: bool, demo_text: str = DEMO_TEXT
) -> str:
    """머리 전체 HTML. 마크다운이 코드 블록으로 읽지 않도록 줄바꿈 없이 만든다."""
    day = brief.created_at.date() if brief else today
    subject = ""
    if brief:
        parts = [brief.posting.company_name, brief.posting.job_title]
        if due := d_day_label(brief.posting.deadline, today):
            parts.append(due)
        subject = " · ".join(parts)
    badge = f'<span class="jb-demo">{demo_text}</span>' if demo else "<span></span>"
    return (
        f'<div class="jb-dateline"><span>{dateline(day)}</span>'
        f"<span>{escape(subject)}</span>{badge}</div>"
        f'<div class="jb-mast">{_box("오늘의 지면", PAGES)}'
        f'<div class="jb-name"><h1>THE JOBBRIEF</h1><p>{TAGLINE}</p></div>'
        f"{_box('취재 기준', coverage_lines(brief))}</div>"
    )


def render_masthead() -> None:
    """현재 브리프 기준으로 머리를 그린다."""
    s = get_settings()
    html = masthead_html(
        current_brief(),
        today=date.today(),
        demo=s.demo_label or s.demo_mode,
        demo_text=DEMO_MODE_TEXT if s.demo_mode else DEMO_TEXT,
    )
    st.markdown(html, unsafe_allow_html=True, anchors=False)


def render_ai_notice() -> None:
    """AI 작성 안내. 분석·서류·면접 탭 아래에만 둔다(뉴스 검색 탭에는 넣지 않는다)."""
    st.markdown(f'<div class="jb-notice">{AI_NOTICE}</div>', unsafe_allow_html=True)
