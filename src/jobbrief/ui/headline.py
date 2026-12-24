"""1면 머리기사(꼭 기억할 3가지)와 하단 출처 목록."""

from __future__ import annotations

from html import escape

import streamlit as st

from jobbrief.schemas.brief import KeyPoint
from jobbrief.ui.components import company_skip_reason, no_data
from jobbrief.ui.notice import notice
from jobbrief.ui.page_notes import SLOTS, page_notes, sources_html, sup_html
from jobbrief.ui.runner import BriefView
from jobbrief.ui.sections import pending
from jobbrief.ui.state import experience_names

KICKER = '<p class="jb-kicker">머리기사 · 꼭 기억할 3가지</p>'


def _title_html(view: BriefView) -> str:
    p = view.posting
    if p is None:
        return ""
    return f"<h2>{escape(p.company_name)} {escape(p.job_title)}, 지원 전에 읽을 세 가지</h2>"


def _column_html(index: int, tag: str, point: KeyPoint | None, numbers: list[int], why: str) -> str:
    # 1·2칸은 이유 문장만 쓴다(접두어가 칸과 아래 상자에 거듭 나와서)
    empty = f"데이터 없음: {why}" if index == 3 else why
    text = escape(" ".join(point.text.split())) if point else empty
    return (
        f'<div class="jb-point"><div class="jb-point-head"><span class="jb-num">{index}</span>'
        f'<span class="jb-tag">{tag}</span></div><p>{text}{sup_html(numbers)}</p></div>'
    )


def render_key_points(view: BriefView) -> None:
    """머리기사: 큰 제목 아래 3단(번호·꼬리표·본문·각주)."""
    head = KICKER + _title_html(view)
    if not view.ready("key"):
        st.markdown(head, unsafe_allow_html=True, anchors=False)
        pending(view, "핵심 요약은 모든 분석이 끝난 뒤 채워집니다.")
        return
    if view.key_points is None:
        st.markdown(head, unsafe_allow_html=True, anchors=False)
        if view.summary_predates:
            notice("info", "이전 버전 브리프라 핵심 요약이 없습니다. 다시 만들면 생깁니다.")
        else:
            no_data(
                view.errors.get("key_summary")
                or company_skip_reason(view)
                or "요약할 브리프 내용이 부족합니다."
            )
        return
    numbers = page_notes(view).headline
    # 1·2칸은 회사 자료가 근거라, 자료가 없으면 그 이유를 적는다
    skipped = company_skip_reason(view)
    reasons = {"company": skipped, "recent_issue": skipped}
    columns = "".join(
        _column_html(
            i, tag, getattr(view.key_points, field), numbers[i - 1], reasons.get(field) or why
        )
        for i, (field, tag, why) in enumerate(SLOTS, start=1)
    )
    st.markdown(
        f'{head}<div class="jb-points">{columns}</div>', unsafe_allow_html=True, anchors=False
    )


def render_sources(view: BriefView) -> None:
    """1면 각주의 출처 목록. 각주가 없으면 아무것도 그리지 않는다."""
    if html := sources_html(page_notes(view, experience_names()).notes.items):
        st.markdown(html, unsafe_allow_html=True)
