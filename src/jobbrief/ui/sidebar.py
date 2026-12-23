"""사이드바: 저장된 브리프 목록과 맨 아래 연결 표시. 키가 없을 때의 본문 경고."""

from __future__ import annotations

import logging

import streamlit as st

from jobbrief.ui.demo import DEMO_NOTICE, is_demo
from jobbrief.ui.notice import notice
from jobbrief.ui.state import (
    api_status,
    brief_label,
    current_brief,
    list_briefs,
    read_brief,
    set_brief,
)

logger = logging.getLogger(__name__)


def render_sidebar() -> None:
    """사이드바 전체."""
    with st.sidebar:
        demo = is_demo()
        if demo:
            st.subheader("데모")
            st.caption(DEMO_NOTICE)
            st.divider()
        st.subheader("저장된 브리프")
        briefs = list_briefs()
        if not briefs:
            st.caption("저장된 브리프가 없습니다.")
        else:
            current = current_brief()
            index = briefs.index(current.id) if current and current.id in briefs else 0
            picked = st.selectbox(
                "브리프",
                briefs,
                index=index,
                format_func=brief_label,
                label_visibility="collapsed",
            )
            st.caption(brief_label(picked))  # 선택 상자 안에서는 긴 이름이 잘려서 한 번 더 표시
            if st.button("불러오기"):
                try:
                    set_brief(read_brief(picked))
                except Exception:
                    logger.exception("브리프 불러오기 실패: %s", picked)
                    notice("error", "브리프를 불러오지 못했습니다(파일이 손상됐을 수 있습니다).")
                else:
                    st.rerun()
        # 데모는 키를 쓰지 않으므로 연결 표시가 없다
        if not demo:
            st.divider()
            st.caption("네이버™는 NAVER®의 등록상표입니다.")
            st.markdown(connection_line_html(api_status()), unsafe_allow_html=True)


def connection_line_html(status: dict[str, bool]) -> str:
    """'연결 ●●●' 한 줄. 점마다 마우스를 올리면(또는 스크린리더로) 이름과 상태가 나온다."""
    dots = "".join(
        f'<span class="jb-dot jb-dot-{"on" if ok else "off"}" role="img" '
        f'title="{name} {state}" aria-label="{name} {state}">●</span>'
        for name, ok in status.items()
        for state in ("설정됨" if ok else "없음",)
    )
    return f'<div class="jb-conn">연결 {dots}</div>'


def missing_key_message(status: dict[str, bool]) -> str | None:
    """없는 키가 있으면 본문에 띄울 경고, 모두 있으면 None."""
    missing = [name for name, ok in status.items() if not ok]
    if not missing:
        return None
    return f"API 키가 없습니다: {', '.join(missing)}. `.env`를 확인하세요."


def render_key_warning() -> None:
    """키가 없을 때만 본문 위에 경고 상자를 그린다(데모는 키를 쓰지 않는다)."""
    if not is_demo() and (message := missing_key_message(api_status())):
        notice("warning", message)
