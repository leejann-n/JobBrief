"""DartClient: 상태코드 해석, 캐시(013 TTL 포함), 재시도. 실제 네트워크 호출 없음."""

from __future__ import annotations

import json
import zipfile
from datetime import timedelta
from io import BytesIO
from pathlib import Path

import httpx
import pytest

from jobbrief.data.dart.client import (
    DartApiError,
    DartAuthError,
    DartClient,
    DartRateLimitError,
)

FIXTURES = Path(__file__).parent / "fixtures" / "dart"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class Server:
    """요청 횟수를 세는 가짜 서버. responses는 순서대로 소비되고 마지막 것이 반복된다."""

    def __init__(self, *responses: httpx.Response) -> None:
        self.responses = list(responses)
        self.calls = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        idx = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        return self.responses[idx]


def make_client(tmp_path: Path, server: Server, **kwargs) -> DartClient:
    return DartClient(
        "TESTKEY",
        cache_dir=tmp_path / "dart",
        transport=httpx.MockTransport(server),
        retry_wait=0,
        **kwargs,
    )


def json_response(name: str, status_code: int = 200) -> httpx.Response:
    return httpx.Response(status_code, text=_fixture(name))


def test_no_api_key_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from jobbrief.config import get_settings

    monkeypatch.delenv("DART_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # .env 없는 디렉터리
    get_settings.cache_clear()
    with pytest.raises(DartAuthError):
        DartClient(cache_dir=tmp_path)
    get_settings.cache_clear()


def test_status_013_is_empty_not_error(tmp_path: Path) -> None:
    client = make_client(tmp_path, Server(json_response("status_013.json")))
    assert client.financial_statements("00000001", 2025) == []
    assert client.company("00000001") is None


def test_status_010_raises_auth_error(tmp_path: Path) -> None:
    client = make_client(tmp_path, Server(json_response("status_010.json")))
    with pytest.raises(DartAuthError):
        client.company("00000001")


def test_status_020_raises_rate_limit(tmp_path: Path) -> None:
    client = make_client(tmp_path, Server(json_response("status_020.json")))
    with pytest.raises(DartRateLimitError):
        client.company("00000001")


def test_unknown_status_raises_api_error(tmp_path: Path) -> None:
    resp = httpx.Response(200, json={"status": "800", "message": "점검"})
    client = make_client(tmp_path, Server(resp))
    with pytest.raises(DartApiError) as info:
        client.company("00000001")
    assert info.value.status == "800"


def test_cache_hit_skips_network(tmp_path: Path) -> None:
    server = Server(json_response("fnltt_manufacturer.json"))
    client = make_client(tmp_path, server)
    first = client.financial_statements("00000001", 2025)
    second = client.financial_statements("00000001", 2025)
    assert first == second and len(first) > 0
    assert server.calls == 1


def test_use_cache_false_always_calls(tmp_path: Path) -> None:
    server = Server(json_response("fnltt_manufacturer.json"))
    client = make_client(tmp_path, server, use_cache=False)
    client.financial_statements("00000001", 2025)
    client.financial_statements("00000001", 2025)
    assert server.calls == 2


def test_cache_has_no_api_key(tmp_path: Path) -> None:
    client = make_client(tmp_path, Server(json_response("fnltt_manufacturer.json")))
    client.financial_statements("00000001", 2025)
    files = list((tmp_path / "dart").rglob("*.json"))
    assert files and all("TESTKEY" not in f.read_text(encoding="utf-8") for f in files)
    assert all("TESTKEY" not in str(f) for f in files)


def test_no_data_cache_expires_after_one_day(tmp_path: Path) -> None:
    now = [1_000_000.0]
    server = Server(json_response("status_013.json"))
    client = make_client(tmp_path, server, clock=lambda: now[0])
    # 캐시 파일의 mtime을 시계 기준으로 맞추기 위해 파일을 직접 갱신한다
    client.financial_statements("00000001", 2025)
    assert server.calls == 1
    cache = next((tmp_path / "dart").rglob("*.json"))
    import os

    os.utime(cache, (now[0], now[0]))

    now[0] += timedelta(hours=23).total_seconds()
    client.financial_statements("00000001", 2025)
    assert server.calls == 1  # TTL 안: 캐시 사용

    now[0] += timedelta(hours=2).total_seconds()
    client.financial_statements("00000001", 2025)
    assert server.calls == 2  # TTL 만료: 재호출


def test_normal_response_cache_never_expires(tmp_path: Path) -> None:
    now = [1_000_000.0]
    server = Server(json_response("fnltt_manufacturer.json"))
    client = make_client(tmp_path, server, clock=lambda: now[0])
    client.financial_statements("00000001", 2025)
    now[0] += timedelta(days=400).total_seconds()
    client.financial_statements("00000001", 2025)
    assert server.calls == 1


def test_error_status_is_not_cached(tmp_path: Path) -> None:
    server = Server(json_response("status_010.json"))
    client = make_client(tmp_path, server)
    for _ in range(2):
        with pytest.raises(DartAuthError):
            client.company("00000001")
    assert server.calls == 2


def test_retries_on_5xx_then_succeeds(tmp_path: Path) -> None:
    server = Server(httpx.Response(503), json_response("fnltt_manufacturer.json"))
    client = make_client(tmp_path, server)
    assert client.financial_statements("00000001", 2025)
    assert server.calls == 2


def test_no_retry_on_4xx(tmp_path: Path) -> None:
    server = Server(httpx.Response(404))
    client = make_client(tmp_path, server)
    with pytest.raises(DartApiError):
        client.company("00000001")
    assert server.calls == 1


def test_gives_up_after_max_attempts(tmp_path: Path) -> None:
    server = Server(httpx.Response(500))
    client = make_client(tmp_path, server, max_attempts=3)
    with pytest.raises(DartApiError):
        client.company("00000001")
    assert server.calls == 3


def test_retries_network_error(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom")
        return json_response("fnltt_manufacturer.json")

    client = DartClient(
        "TESTKEY",
        cache_dir=tmp_path / "dart",
        transport=httpx.MockTransport(handler),
        retry_wait=0,
    )
    assert client.financial_statements("00000001", 2025)
    assert calls["n"] == 2


def test_zip_download_and_error_xml(tmp_path: Path) -> None:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("CORPCODE.xml", _fixture("corpCode_small.xml"))
    server = Server(httpx.Response(200, content=buf.getvalue()))
    client = make_client(tmp_path, server)
    assert client.corp_codes()[:2] == b"PK"
    client.corp_codes()
    assert server.calls == 1  # ZIP도 캐시

    err = b"<result><status>014</status><message>no file</message></result>"
    client2 = make_client(tmp_path / "b", Server(httpx.Response(200, content=err)))
    assert client2.document("20250101000001") is None

    err10 = b"<result><status>010</status><message>bad key</message></result>"
    client3 = make_client(tmp_path / "c", Server(httpx.Response(200, content=err10)))
    with pytest.raises(DartAuthError):
        client3.corp_codes()


def test_disclosures_paginates(tmp_path: Path) -> None:
    pages = [
        httpx.Response(200, json={"status": "000", "total_page": 2, "list": [{"rcept_no": "1"}]}),
        httpx.Response(200, json={"status": "000", "total_page": 2, "list": [{"rcept_no": "2"}]}),
    ]
    client = make_client(tmp_path, Server(*pages))
    rows = client.disclosures("00000001", "20250101", "20251231")
    assert [r["rcept_no"] for r in rows] == ["1", "2"]


def test_fixture_is_valid_json() -> None:
    assert json.loads(_fixture("fnltt_bank.json"))["status"] == "000"
