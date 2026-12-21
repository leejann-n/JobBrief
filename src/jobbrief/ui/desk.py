"""2·3면이 함께 쓰는 지면 배치: 본문 단(720px)과 보조 단."""

from __future__ import annotations

import streamlit as st
from streamlit.delta_generator import DeltaGenerator

COUNT_HINT = "Ctrl+Enter를 누르면 글자 수가 갱신됩니다"  # 입력칸 아래 안내


def desk(page: str) -> tuple[DeltaGenerator, DeltaGenerator]:
    """(본문 단, 보조 단). 모든 탭이 한 화면에 그려지므로 키에 면 이름을 붙인다."""
    box = st.container(key=f"jb-desk-{page}")
    main, aside = box.columns([72, 30])
    return main.container(key=f"jb-main-{page}"), aside.container(key=f"jb-aside-{page}")
