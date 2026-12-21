"""사이드바: API 키 상태, 저장된 브리프 목록."""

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
        # 데모는 키를 쓰지 않고 네이버 기능도 없으므로 키 상태·상표 문구를 빼고 안내만 둔다
        if is_demo():
            st.subheader("데모")
            st.caption(DEMO_NOTICE)
        else:
            st.subheader("API 키 상태")
            for name, ok in api_status().items():
                st.markdown(f"{name} — {'설정됨' if ok else '없음'}")
            st.caption("네이버™는 NAVER®의 등록상표입니다.")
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
