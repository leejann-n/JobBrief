"""NaverNewsClient 테스트: MockTransport만 사용(실제 호출 없음)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from jobbrief.data.news.client import NaverApiError, NaverAuthError, NaverNewsClient

ITEMS = [
    {
        "title": "<b>가상전자</b> &quot;둘째&quot; 소식",
        "originallink": "https://media.test/2?input=1",
        "link": "https://n.news.naver.com/2",
        "description": "요약 &amp; 설명",
        "pubDate": "Fri, 11 Dec 2026 12:39:00 +0900",
    },
    {
        "title": "첫째보다 뒤에 온 소식",
        "originallink": "",
        "link": "https://n.news.naver.com/1",
        "description": "",
        "pubDate": "날짜 형식이 아님",
    },
]


def _client(handler, **kw) -> NaverNewsClient:
    return NaverNewsClient(
        "test-id", "test-secret", transport=httpx.MockTransport(handler), retry_wait=0, **kw
    )


def _ok(request: httpx.Request) -> httpx.Response:
    # 실제 응답처럼 content-type이 text/plain이다.
    body = json.dumps({"total": 2, "items": ITEMS}, ensure_ascii=False)
    return httpx.Response(200, text=body, headers={"content-type": "text/plain;charset=UTF-8"})


def test_search_returns_api_strings_unchanged_in_api_order() -> None:
    items = _client(_ok).search("가상전자")

    assert [i.model_dump(by_alias=True) for i in items] == ITEMS  # 거르지도 바꾸지도 않는다


def test_search_sends_query_sort_and_hub_headers() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ok(request)

    _client(handler).search("가상전자", sort="date")

    req = seen[0]
    assert req.url.host == "naverapihub.apigw.ntruss.com"
    assert req.url.path == "/search/v1/news"
    assert req.headers["X-NCP-APIGW-API-KEY-ID"] == "test-id"
    assert req.headers["X-NCP-APIGW-API-KEY"] == "test-secret"
    assert dict(req.url.params) == {"query": "가상전자", "sort": "date", "display": "20"}


def test_search_writes_no_file_and_requests_every_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _ok(request)

    client = _client(handler)
    client.search("가상전자")
    client.search("가상전자")

    assert len(calls) == 2
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


@pytest.mark.parametrize("args", [{"display": 0}, {"display": 101}, {"sort": "rank"}])
def test_invalid_arguments(args: dict) -> None:
    with pytest.raises(ValueError):
        _client(_ok).search("가상전자", **args)


def test_auth_error_message() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text=json.dumps({"errorCode": "024", "errorMessage": "x"}))

    with pytest.raises(NaverAuthError, match="NAVER_CLIENT_ID"):
        _client(handler).search("가상전자")


def test_server_error_is_retried_then_raised() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(500, text="{}")

    with pytest.raises(NaverApiError):
        _client(handler).search("가상전자")
    assert len(calls) == 3


def test_unparsable_body_error_does_not_carry_the_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>본문표식</html>")

    with pytest.raises(NaverApiError) as caught:
        _client(handler).search("가상전자")

    assert "본문표식" not in str(caught.value)
    assert caught.value.__suppress_context__  # 트레이스백 로그에도 본문이 따라가지 않는다


def test_missing_keys(settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NAVER_CLIENT_ID", "")
    monkeypatch.setenv("NAVER_CLIENT_SECRET", "")
    with pytest.raises(NaverAuthError):
        NaverNewsClient()
