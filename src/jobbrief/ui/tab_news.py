"""뉴스 검색 탭: 네이버 검색결과를 받은 그대로 목록으로 보여 준다.

NAVER API HUB 검색 API 특약(1.2~1.4)에 맞춘다.

- 결과의 순서·문자열을 바꾸지 않고, 결과 앞뒤·사이에 다른 콘텐츠를 넣지 않는다.
- 이 세션의 메모리(`st.session_state`)에만 두고, 새 검색을 하거나 24시간이 지나면 지운다.
- 파일·`st.cache_*`·로그에 남기지 않고, 브리프에 넣지 않으며, AI에 입력하지 않는다.
"""

from __future__ import annotations

import re
from collections.abc import Callable, MutableMapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html import escape, unescape
from typing import Any
from urllib.parse import urlsplit

import streamlit as st

from jobbrief.config import get_settings
from jobbrief.data.news.client import NaverError, NaverNewsClient
from jobbrief.schemas.news import NewsItem
from jobbrief.ui.notice import notice

RETENTION = timedelta(hours=24)
SWEEP = timedelta(minutes=1)  # 화면을 켜 둔 채여도 이 간격으로 만료를 확인한다
STATE_KEY = "naver_news_search"
SORT_LABELS = {"sim": "관련도순", "date": "최신순"}
_BOLD_RE = re.compile(r"(</?b>)")


@dataclass(frozen=True)
class NewsSearch:
    """세션 메모리에만 두는 검색 한 번의 결과."""

    query: str
    items: list[NewsItem]
    fetched_at: datetime


def current_search(state: MutableMapping[Any, Any], now: datetime) -> NewsSearch | None:
    """아직 보관해도 되는 결과. 24시간이 다 되면 상태에서 지우고 None."""
    search = state.get(STATE_KEY)
    if search is not None and now - search.fetched_at >= RETENTION - SWEEP:
        del state[STATE_KEY]
        return None
    return search


def run_search(
    state: MutableMapping[Any, Any],
    query: str,
    sort: str,
    *,
    client_factory: Callable[[], NaverNewsClient],
    now: datetime,
) -> None:
    """이전 결과를 먼저 지우고 새로 검색한다. 실패하면 상태에는 아무것도 남지 않는다."""
    state.pop(STATE_KEY, None)
    with client_factory() as client:
        items = client.search(query, sort=sort)
    state[STATE_KEY] = NewsSearch(query=query, items=items, fetched_at=now)


def text_html(raw: str) -> str:
    """API 문자열을 글자 그대로 보이게 한다. 검색어 강조 `<b>`만 태그로 살린다."""
    return "".join(
        part if part in ("<b>", "</b>") else escape(unescape(part)) for part in _BOLD_RE.split(raw)
    )


def _web_url(url: str) -> str | None:
    try:
        return url if urlsplit(url).scheme in ("http", "https") else None
    except ValueError:
        return None


def _is_naver(url: str) -> bool:
    host = urlsplit(url).netloc
    return host == "naver.com" or host.endswith(".naver.com")


def _anchor(url: str, inner: str) -> str:
    return f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">{inner}</a>'


def _item_html(item: NewsItem) -> str:
    original = _web_url(item.originallink) or _web_url(item.link)
    title = text_html(item.title)
    meta = []
    if original:
        title = _anchor(original, title)
        meta.append(f"출처: {escape(urlsplit(original).netloc)}")
    if item.pub_date:
        meta.append(escape(item.pub_date))
    naver = _web_url(item.link)
    if naver and naver != original and _is_naver(naver):
        meta.append(_anchor(naver, "네이버"))
    return (
        f'<div style="margin-bottom:1rem"><div>{title}</div>'
        f"<div>{text_html(item.description)}</div>"
        f"<small>{' · '.join(meta)}</small></div>"
    )


def results_html(items: list[NewsItem]) -> str:
    """검색결과 목록 HTML(API가 준 순서 그대로)."""
    return "<div>" + "".join(_item_html(item) for item in items) + "</div>"


def _has_keys() -> bool:
    settings = get_settings()
    secret = settings.naver_client_secret
    return bool(settings.naver_client_id and secret and secret.get_secret_value())


def _search(query: str, sort: str) -> None:
    if not query:
        st.session_state.pop(STATE_KEY, None)
        notice("warning", "검색어를 입력하세요.")
        return
    try:
        run_search(
            st.session_state,
            query,
            sort,
            client_factory=NaverNewsClient,
            now=datetime.now(UTC),
        )
    except NaverError as exc:
        notice("error", str(exc))


@st.fragment(run_every=SWEEP)
def _render_results() -> None:
    search = current_search(st.session_state, datetime.now(UTC))
    if search is None:
        return
    st.subheader(f"네이버 검색결과 · {search.query}")
    if search.items:
        st.html(results_html(search.items))
    else:
        notice("info", "검색 결과가 없습니다.")


def render_news_tab() -> None:
    """검색 입력과 결과 목록."""
    if not _has_keys():
        notice(
            "info",
            "네이버 API 키가 없어 뉴스 검색을 쓸 수 없습니다. "
            "`.env`에 NAVER_CLIENT_ID/NAVER_CLIENT_SECRET을 설정하세요.",
        )
        return
    with st.form("news_search"):
        query = st.text_input("검색어")
        sort = st.radio("정렬", list(SORT_LABELS), format_func=SORT_LABELS.get, horizontal=True)
        submitted = st.form_submit_button("검색")
    if submitted:
        _search(query.strip(), sort)
    _render_results()
