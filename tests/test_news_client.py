"""NaverNewsClient 테스트: MockTransport만 사용(실제 호출 없음)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from jobbrief.data.news.client import (
    STORED_FIELDS,
    NaverApiError,
    NaverAuthError,
    NaverNewsClient,
)

ITEM = {
    "title": "<b>삼성전자</b> 소식",
    "originallink": "https://media.test/1?input=1",
    "link": "https://n.news.naver.com/1",
    "description": "요약 &quot;텍스트&quot;",
    "pubDate": "Fri, 11 Dec 2026 12:39:00 +0900",
    "body": "기사 본문(저장되면 안 됨)",
    "content": "또 다른 본문",
}


def _client(tmp_path: Path, handler, **kw) -> NaverNewsClient:
    return NaverNewsClient(
        "test-id",
        "test-secret",
        cache_dir=tmp_path / "news",
        transport=httpx.MockTransport(handler),
        retry_wait=0,
        today=lambda: date(2026, 12, 11),
        **kw,
    )


def _ok(request: httpx.Request) -> httpx.Response:
    # 실제 응답처럼 content-type이 text/plain이다.
    body = json.dumps({"total": 1, "items": [ITEM]}, ensure_ascii=False)
    return httpx.Response(200, text=body, headers={"content-type": "text/plain;charset=UTF-8"})


def test_search_parses_text_plain_and_sends_hub_headers(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ok(request)

    items = _client(tmp_path, handler).search("삼성전자", sort="date")
    assert len(items) == 1
    assert items[0].pub_date.year == 2026
    req = seen[0]
    assert req.url.host == "naverapihub.apigw.ntruss.com"
    assert req.url.path == "/search/v1/news"
    assert req.headers["X-NCP-APIGW-API-KEY-ID"] == "test-id"
    assert req.headers["X-NCP-APIGW-API-KEY"] == "test-secret"
    assert req.url.params["display"] == "100"


def test_cache_stores_only_allowed_fields_and_is_reused(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return _ok(request)

    client = _client(tmp_path, handler)
    client.search("삼성전자")
    client.search("삼성전자")
    assert calls["n"] == 1
    files = list((tmp_path / "news" / "2026-12-11").glob("*.json"))
    assert len(files) == 1
    stored = json.loads(files[0].read_text(encoding="utf-8"))
    assert set(stored["items"][0]) == set(STORED_FIELDS)
    assert "본문" not in files[0].read_text(encoding="utf-8")
    assert "test-secret" not in files[0].read_text(encoding="utf-8")


def test_auth_error_has_clear_message(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401, text='{"errorCode":"024","errorMessage":"Authentication failed"}'
        )

    with pytest.raises(NaverAuthError, match="NAVER_CLIENT_ID"):
        _client(tmp_path, handler).search("삼성전자")


def test_retries_on_5xx_then_succeeds(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, text="busy")
        return _ok(request)

    assert len(_client(tmp_path, handler).search("삼성전자")) == 1
    assert calls["n"] == 3


def test_4xx_not_retried(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(400, text='{"errorCode":"SE03","errorMessage":"bad start"}')

    with pytest.raises(NaverApiError) as exc:
        _client(tmp_path, handler).search("삼성전자")
    assert exc.value.code == "SE03" and calls["n"] == 1


def test_parameter_validation(tmp_path: Path) -> None:
    client = _client(tmp_path, _ok)
    with pytest.raises(ValueError):
        client.search("x", display=101)
    with pytest.raises(ValueError):
        client.search("x", start=1001)
    with pytest.raises(ValueError):
        client.search("x", sort="foo")  # type: ignore[arg-type]


def test_missing_keys_raise(tmp_path: Path) -> None:
    with pytest.raises(NaverAuthError):
        NaverNewsClient("", "", cache_dir=tmp_path)
