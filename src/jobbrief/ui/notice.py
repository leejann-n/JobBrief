"""안내·성공·경고·오류 상자 하나. 글자 라벨과 테두리 굵기로 구분하고 색에만 기대지 않는다."""

from __future__ import annotations

import re
from html import escape
from typing import Literal

import streamlit as st

NoticeKind = Literal["error", "warning", "info", "success"]
# 종류 → (앞에 붙는 글자, ARIA 역할). alert는 스크린리더가 바로 읽고 status는 차례가 되면 읽는다
KINDS: dict[str, tuple[str, str]] = {
    "error": ("오류", "alert"),
    "warning": ("주의", "alert"),
    "info": ("안내", "status"),
    "success": ("완료", "status"),
}


def notice_html(kind: NoticeKind, message: str) -> str:
    """상자 HTML. 메시지는 이스케이프하고 `**굵게**`와 백틱만 살린다."""
    label, role = KINDS[kind]
    body = escape(" ".join(message.split()), quote=False)
    body = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", body)
    body = re.sub(r"`([^`]+)`", r"<code>\1</code>", body)
    return (
        f'<div class="jb-notebox jb-notebox-{kind}" role="{role}">'
        f"<strong>{label}</strong><span>{body}</span></div>"
    )


def notice(kind: NoticeKind, message: str) -> None:
    """지금 위치에 안내 상자를 그린다."""
    st.markdown(notice_html(kind, message), unsafe_allow_html=True)


def count_html(message: str, *, over: bool, limited: bool) -> str:
    """글자 수 줄. 초과면 주의 상자로 보이고, 스크린리더에는 초과 여부만 알린다.

    DOM이 유지돼야 바뀐 것만 읽으므로 초과 여부와 상관없이 같은 구조를 낸다.
    """
    box = "jb-notebox jb-notebox-warning" if over else "jb-count"
    label = KINDS["warning"][0] if over else ""
    spoken = ""
    if limited:
        spoken = "글자 수 제한을 넘었습니다." if over else "글자 수 제한 안입니다."
    return (
        f'<div class="{box}"><strong>{label}</strong><span>{escape(message, quote=False)}</span>'
        f'<span class="jb-sr" role="status">{spoken}</span></div>'
    )
