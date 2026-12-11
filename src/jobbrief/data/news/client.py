"""네이버 뉴스 검색 클라이언트(NAVER API HUB). 타임아웃·재시도·하루 단위 원본 캐시.

캐시에는 `NewsItem`의 5개 필드(title, description, link, originallink, pubDate)만 남긴다.
"""

from __future__ import annotations

import hashlib
import json
import logging
import ssl
from collections.abc import Callable
from datetime import date
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from tenacity import (
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
    wait_none,
)

from jobbrief.schemas.news import NewsItem

logger = logging.getLogger(__name__)

NAVER_NEWS_URL = "https://naverapihub.apigw.ntruss.com/search/v1/news"
MAX_DISPLAY = 100
MAX_START = 1000
STORED_FIELDS = ("title", "description", "link", "originallink", "pubDate")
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
    code = str(body.get("errorCode", "")) if isinstance(body, dict) else ""
    message = str(body.get("errorMessage", response.text[:120])) if isinstance(body, dict) else ""
    if response.status_code in (401, 403) or code in _AUTH_CODES:
        return NaverAuthError(
            f"네이버 인증 실패(HTTP {response.status_code} {code}): NAVER_CLIENT_ID/SECRET과 "
            "API HUB 검색 API 사용 설정을 확인하세요."
        )
    if response.status_code == 429:
        return NaverRateLimitError("네이버 API 호출 한도를 초과했습니다.")
    return NaverApiError(response.status_code, code, message)


def _to_item(raw: dict[str, Any]) -> NewsItem | None:
    """응답 항목을 NewsItem으로. 필수 필드가 없거나 날짜가 깨졌으면 None."""
    try:
        return NewsItem(
            title=str(raw["title"]),
            description=str(raw.get("description", "")),
            link=str(raw.get("link", "")),
            originallink=str(raw.get("originallink", "")),
            pub_date=parsedate_to_datetime(str(raw["pubDate"])),
        )
    except (KeyError, TypeError, ValueError):
        logger.warning("해석할 수 없는 뉴스 항목을 건너뜁니다")
        return None


class NaverNewsClient:
    """네이버 뉴스 검색(API HUB). 같은 쿼리는 하루 동안 `data/raw/news/{날짜}/`에 캐시한다."""

    def __init__(
        self,
        client_id: str | None = None,
        client_secret: str | None = None,
        *,
        cache_dir: Path | None = None,
        use_cache: bool = True,
        timeout: float = 20.0,
        max_attempts: int = 3,
        retry_wait: float = 1.0,
        transport: httpx.BaseTransport | None = None,
        today: Callable[[], date] = date.today,
    ) -> None:
        if client_id is None or client_secret is None or cache_dir is None:
            from jobbrief.config import get_settings

            settings = get_settings()
            client_id = client_id or settings.naver_client_id
            if client_secret is None and settings.naver_client_secret is not None:
                client_secret = settings.naver_client_secret.get_secret_value()
            if cache_dir is None:
                cache_dir = settings.raw_dir / "news"
        if not client_id or not client_secret:
            raise NaverAuthError("NAVER_CLIENT_ID/NAVER_CLIENT_SECRET이 설정되지 않았습니다(.env)")
        self.cache_dir = cache_dir
        self.use_cache = use_cache
        self._today = today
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

    def _cache_path(self, params: dict[str, Any]) -> Path:
        digest = hashlib.sha1(
            json.dumps(params, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        return self.cache_dir / self._today().isoformat() / f"{digest}.json"

    def _request(self, params: dict[str, Any]) -> httpx.Response:
        def attempt() -> httpx.Response:
            response = self._http.get(NAVER_NEWS_URL, params=params)
            response.raise_for_status()
            return response

        try:
            return self._retrying(attempt)
        except httpx.HTTPStatusError as exc:
            raise _error_from(exc.response) from exc
        except httpx.HTTPError as exc:
            raise NaverApiError(0, "NETWORK", f"네트워크 오류: {type(exc).__name__}") from exc

    def search(
        self,
        query: str,
        display: int = MAX_DISPLAY,
        start: int = 1,
        sort: Literal["date", "sim"] = "date",
    ) -> list[NewsItem]:
        """뉴스를 검색한다(display 1~100, start 1~1000)."""
        if not 1 <= display <= MAX_DISPLAY:
            raise ValueError(f"display는 1~{MAX_DISPLAY}: {display}")
        if not 1 <= start <= MAX_START:
            raise ValueError(f"start는 1~{MAX_START}: {start}")
        if sort not in ("date", "sim"):
            raise ValueError(f"sort는 date|sim: {sort}")
        params = {"query": query, "display": display, "start": start, "sort": sort}
        cache = self._cache_path(params)
        if self.use_cache and cache.exists():
            logger.debug("뉴스 캐시 적중: %s", cache.name)
            stored = json.loads(cache.read_text(encoding="utf-8"))["items"]
        else:
            response = self._request(params)
            # content-type이 text/plain이라 본문을 직접 파싱한다. 허용 필드만 추려 둔다.
            stored = [
                {k: raw.get(k, "") for k in STORED_FIELDS}
                for raw in json.loads(response.text).get("items", [])
            ]
            if self.use_cache:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(
                    json.dumps({**params, "items": stored}, ensure_ascii=False), encoding="utf-8"
                )
        return [item for raw in stored if (item := _to_item(raw)) is not None]
