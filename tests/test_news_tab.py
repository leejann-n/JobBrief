"""뉴스 검색 탭: 받은 그대로 표시, 세션 메모리에만 보관, 흔적 없음(가짜 응답만 사용)."""

from __future__ import annotations

import ast
import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.config import get_settings
from jobbrief.data.news.client import NaverApiError, NaverNewsClient
from jobbrief.schemas.news import NewsItem
from jobbrief.ui import tab_news

MARK = "검색표식"
T0 = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[1]


def _raw(n: int, **over: str) -> dict:
    return {
        "title": f"<b>가상전자</b> {MARK}{n} &quot;$100$&quot; **x**",
        "description": f"{MARK}{n} 요약 [대괄호](x)",
        "link": f"https://n.news.naver.com/{n}",
        "originallink": f"https://media{n}.test/a",
        "pubDate": "Thu, 17 Dec 2026 08:00:00 +0900",
        **over,
    }


def _item(n: int, **over: str) -> NewsItem:
    return NewsItem.model_validate(_raw(n, **over))


class Server:
    """요청 수를 세는 가짜 검색 API."""

    def __init__(self) -> None:
        self.requests = 0
        self.fail = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        if self.fail:
            return httpx.Response(400, text=json.dumps({"errorCode": "SE01"}))
        body = json.dumps({"items": [_raw(2), _raw(1)]}, ensure_ascii=False)
        return httpx.Response(200, text=body)


def _factory(server: Server):
    return lambda: NaverNewsClient(
        "id", "secret", transport=httpx.MockTransport(server), retry_wait=0
    )


@pytest.fixture
def keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """가짜 네이버 키와 임시 데이터 폴더(작업 폴더도 옮겨 모든 파일 생성을 감시한다)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NAVER_CLIENT_ID", "fake-id")
    monkeypatch.setenv("NAVER_CLIENT_SECRET", "fake-secret")
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


def _tab_app() -> None:
    from jobbrief.ui.tab_news import render_news_tab

    render_news_tab()


def _html(at: AppTest) -> str:
    return "".join(e.proto.body for e in at.get("html"))


# ── 표시: 받은 내용·순서 그대로 ──
def test_title_html_keeps_bold_and_shows_everything_else_as_text() -> None:
    shown = tab_news.text_html("<b>가상</b> &quot;A&quot; &lt;x&gt; <script>y</script> $1$ **z**")

    assert shown == ("<b>가상</b> &quot;A&quot; &lt;x&gt; &lt;script&gt;y&lt;/script&gt; $1$ **z**")


def test_results_html_keeps_api_order_text_source_and_links() -> None:
    html = tab_news.results_html([_item(2), _item(1)])

    assert html.index(f"{MARK}2") < html.index(f"{MARK}1")
    assert 'href="https://media2.test/a"' in html  # 제목은 원문으로
    assert 'href="https://n.news.naver.com/2"' in html
    assert "출처: media2.test" in html
    assert "Thu, 17 Dec 2026 08:00:00 +0900" in html  # 날짜도 받은 문자열 그대로
    assert f"{MARK}2 요약 [대괄호](x)" in html


def test_results_html_falls_back_to_link_and_refuses_other_schemes() -> None:
    no_original = tab_news.results_html([_item(1, originallink="")])
    assert 'href="https://n.news.naver.com/1"' in no_original
    assert "출처: n.news.naver.com" in no_original

    bad = tab_news.results_html([_item(1, originallink="javascript:alert(1)", link="data:x")])
    assert "href" not in bad and f"{MARK}1" in bad


# ── 보관: 새 검색 또는 24시간 ──
def test_results_live_only_until_24_hours(keys: Path) -> None:
    state: dict = {}
    tab_news.run_search(state, "가상전자", "sim", client_factory=_factory(Server()), now=T0)

    assert tab_news.current_search(state, T0 + timedelta(hours=23)) is not None
    assert tab_news.current_search(state, T0 + timedelta(hours=24)) is None
    assert state == {}  # 화면에서만 숨기는 것이 아니라 메모리에서 지운다


def test_new_search_replaces_results_and_a_failed_one_leaves_nothing(keys: Path) -> None:
    server, state = Server(), {}
    tab_news.run_search(state, "가상전자", "sim", client_factory=_factory(server), now=T0)
    tab_news.run_search(state, "다른 회사", "date", client_factory=_factory(server), now=T0)

    assert list(state) == [tab_news.STATE_KEY]
    assert state[tab_news.STATE_KEY].query == "다른 회사"

    server.fail = True
    with pytest.raises(NaverApiError):
        tab_news.run_search(state, "또 다른", "sim", client_factory=_factory(server), now=T0)
    assert state == {}


# ── 화면 ──
def test_search_shows_results_and_leaves_no_trace(
    keys: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    server = Server()
    monkeypatch.setattr(tab_news, "NaverNewsClient", _factory(server))
    at = AppTest.from_function(_tab_app, default_timeout=30).run()
    assert server.requests == 0 and _html(at) == ""  # 누르기 전에는 호출하지 않는다

    with caplog.at_level(logging.DEBUG):
        at.text_input[0].set_value("가상전자")
        at.button[0].click().run()

        assert not at.exception
        assert server.requests == 1
        assert f"{MARK}2" in _html(at)
        assert [s.value for s in at.subheader] == ["네이버 검색결과 · 가상전자"]
        assert not at.markdown and not at.caption  # 결과 앞뒤에 넣는 내용 없음(안내 상자 포함)

        at.run()  # 다른 조작으로 다시 그려도 세션 메모리의 결과를 쓴다
        assert server.requests == 1 and f"{MARK}2" in _html(at)

        at.button[0].click().run()  # 같은 검색어라도 캐시하지 않고 다시 요청한다
        assert server.requests == 2

    assert MARK not in caplog.text
    written = [p for p in keys.rglob("*") if p.is_file()]
    assert not [p for p in written if MARK.encode() in p.read_bytes()]


def test_expired_results_are_not_shown(keys: Path) -> None:
    at = AppTest.from_function(_tab_app, default_timeout=30)
    at.session_state[tab_news.STATE_KEY] = tab_news.NewsSearch(
        query="가상전자", items=[_item(1)], fetched_at=datetime.now(UTC) - timedelta(hours=25)
    )
    at.run()

    assert _html(at) == "" and not at.subheader
    assert tab_news.STATE_KEY not in at.session_state


def test_tab_without_keys_does_not_search(keys: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NAVER_CLIENT_ID", "")
    monkeypatch.setenv("NAVER_CLIENT_SECRET", "")
    get_settings.cache_clear()

    at = AppTest.from_function(_tab_app, default_timeout=30).run()

    assert not at.button and "네이버 API 키" in at.markdown[0].value


def test_news_modules_use_no_cache_and_write_no_files() -> None:
    banned = {"cache", "lru_cache", "cache_data", "cache_resource", "write_text", "write_bytes"}
    for name in ("ui/tab_news.py", "data/news/client.py"):
        source = (ROOT / "src" / "jobbrief" / name).read_text(encoding="utf-8")
        used: set[str] = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Attribute):
                used.add(node.attr)
            elif isinstance(node, ast.Name):
                used.add(node.id)
        assert not used & (banned | {"open", "logging"})
