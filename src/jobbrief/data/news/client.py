"""네이버 뉴스 검색 클라이언트(NAVER API HUB). 타임아웃·재시도만 처리한다.

네이버 검색 API 특약(1.3)이 검색 결과의 저장·캐시·AI 입력을 금지한다. 그래서 이 모듈은 파일을
읽거나 쓰지 않고 결과를 로그에 남기지 않는다. 결과는 뉴스 검색 탭(`ui/tab_news.py`)만 쓴다.
"""

from __future__ import annotations

import json
import ssl
from typing import Literal

import httpx
from tenacity import (
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
    wait_none,
)

from jobbrief.schemas.news import NewsItem

NAVER_NEWS_URL = "https://naverapihub.apigw.ntruss.com/search/v1/news"
MAX_DISPLAY = 100
DEFAULT_DISPLAY = 20
_AUTH_CODES = {"024"}


class NaverError(Exception):
    """네이버 뉴스 클라이언트 오류의 기반 클래스."""


class NaverAuthError(NaverError):
    """인증 실패(키 오류, API HUB 이관 전 엔드포인트 사용 등)."""


class NaverRateLimitError(NaverError):
    """호출 한도 초과."""


class NaverApiError(NaverError):
    """그 밖의 API 오류(잘못된 파라미터 등)."""

    def __init__(self, status: int, code: str, message: str) -> None:
        self.status = status
        self.code = code
        super().__init__(f"네이버 API 오류 HTTP {status} {code}: {message}")


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.TransportError):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500


def _error_from(response: httpx.Response) -> NaverError:
    try:
        body = json.loads(response.text)
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    code = str(body.get("errorCode", ""))
    if response.status_code in (401, 403) or code in _AUTH_CODES:
        return NaverAuthError(
            f"네이버 인증 실패(HTTP {response.status_code} {code}): NAVER_CLIENT_ID/SECRET과 "
            "API HUB 검색 API 사용 설정을 확인하세요."
        )
    if response.status_code == 429:
        return NaverRateLimitError("네이버 API 호출 한도를 초과했습니다.")
    return NaverApiError(response.status_code, code, str(body.get("errorMessage", "")))


class NaverNewsClient:
    """네이버 뉴스 검색(API HUB). 검색할 때마다 API를 호출한다."""

    def __init__(
        self,
        client_id: str | None = None,
        client_secret: str | None = None,
        *,
        timeout: float = 20.0,
        max_attempts: int = 3,
        retry_wait: float = 1.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if client_id is None or client_secret is None:
            from jobbrief.config import get_settings

            settings = get_settings()
            client_id = client_id or settings.naver_client_id
            if client_secret is None and settings.naver_client_secret is not None:
                client_secret = settings.naver_client_secret.get_secret_value()
        if not client_id or not client_secret:
            raise NaverAuthError("NAVER_CLIENT_ID/NAVER_CLIENT_SECRET이 설정되지 않았습니다(.env)")
        self._http = httpx.Client(
            timeout=timeout,
            transport=transport,
            verify=ssl.create_default_context(),
            headers={
                "X-NCP-APIGW-API-KEY-ID": client_id,
                "X-NCP-APIGW-API-KEY": client_secret,
            },
        )
        self._retrying = Retrying(
            retry=retry_if_exception(_is_retryable),
            stop=stop_after_attempt(max_attempts),
            wait=wait_exponential(multiplier=retry_wait, max=10) if retry_wait > 0 else wait_none(),
            reraise=True,
        )

    def close(self) -> None:
        """HTTP 클라이언트를 닫는다."""
        self._http.close()

    def __enter__(self) -> NaverNewsClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _request(self, params: dict[str, str | int]) -> httpx.Response:
        def attempt() -> httpx.Response:
            response = self._http.get(NAVER_NEWS_URL, params=params)
            response.raise_for_status()
            return response

        try:
            return self._retrying(attempt)
        except httpx.HTTPStatusError as exc:
            raise _error_from(exc.response) from None
        except httpx.HTTPError as exc:
            raise NaverApiError(0, "NETWORK", f"네트워크 오류: {type(exc).__name__}") from exc

    def search(
        self,
        query: str,
        *,
        sort: Literal["sim", "date"] = "sim",
        display: int = DEFAULT_DISPLAY,
    ) -> list[NewsItem]:
        """뉴스를 검색해 API가 준 순서와 문자열 그대로 돌려준다(display 1~100)."""
        if not 1 <= display <= MAX_DISPLAY:
            raise ValueError(f"display는 1~{MAX_DISPLAY}: {display}")
        if sort not in ("sim", "date"):
            raise ValueError(f"sort는 sim|date: {sort}")
        response = self._request({"query": query, "display": display, "sort": sort})
        try:
            # content-type이 text/plain이라 본문을 직접 파싱한다.
            return [NewsItem.model_validate(raw) for raw in json.loads(response.text)["items"]]
        except (ValueError, KeyError, TypeError):
            # 원래 예외에는 응답 본문이 담길 수 있어 연결하지 않는다.
            raise NaverApiError(200, "PARSE", "응답을 해석할 수 없습니다") from None
