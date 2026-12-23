"""JobBrief Streamlit 앱 진입점.

실행: uv run streamlit run src/jobbrief/ui/app.py
"""

from __future__ import annotations

from collections.abc import Callable

import streamlit as st

from jobbrief.logging_setup import setup_logging
from jobbrief.ui.demo import is_demo
from jobbrief.ui.experience_editor import render_experience_editor
from jobbrief.ui.masthead import render_ai_notice, render_masthead
from jobbrief.ui.sidebar import render_key_warning, render_sidebar
from jobbrief.ui.state import ensure_demo_brief
from jobbrief.ui.tab_analysis import render_analysis_tab
from jobbrief.ui.tab_documents import render_documents_tab
from jobbrief.ui.tab_interview import render_interview_tab
from jobbrief.ui.tab_news import render_news_tab
from jobbrief.ui.theme import CSS, INK, PAPER

# 브라우저 탭 아이콘: 제호 머리글자
FAVICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    f'<rect width="32" height="32" fill="{INK}"/>'
    f'<text x="16" y="25" text-anchor="middle" font-family="Georgia,serif" font-size="26" '
    f'font-weight="700" fill="{PAPER}">J</text></svg>'
)


def _with_ai_notice(render: Callable[[], None]) -> None:
    """본문 자리를 먼저 잡고 안내를 그 아래에 둔다(분석이 도는 동안에도 안내가 보이게)."""
    body = st.container()
    render_ai_notice()
    with body:
        render()


def main() -> None:
    """앱 레이아웃: 사이드바 + 제호 + 다섯 개의 탭(데모 모드는 뉴스 검색 없이 네 개)."""
    st.set_page_config(page_title="JobBrief", page_icon=FAVICON, layout="wide")
    setup_logging()
    st.html(CSS)
    ensure_demo_brief()  # 데모 모드에서만: 첫 예시를 바로 보여 준다
    render_sidebar()
    render_masthead()
    render_key_warning()
    labels = ["1면 · 분석", "2면 · 서류 준비", "3면 · 면접 준비", "4면 · 내 경험"]
    demo = is_demo()
    tabs = st.tabs(labels if demo else [*labels, "뉴스 검색"])
    analysis, documents, interview, experiences = tabs[:4]
    with analysis:
        _with_ai_notice(render_analysis_tab)
    # 2·3면 본문은 신문 단 너비(720px)로 읽는다. 옆에 보조 단이 있어 각 면 안(ui/desk.py)에서
    # 나눈다. 4면은 표 중심이라 지면 전체 폭을 쓴다
    with documents:
        _with_ai_notice(render_documents_tab)
    with interview:
        _with_ai_notice(render_interview_tab)
    with experiences:
        render_experience_editor()
    if not demo:  # 네이버 뉴스 검색은 데모에 없다(외부 호출)
        with tabs[4]:
            render_news_tab()


main()
