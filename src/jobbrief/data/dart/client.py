"""OpenDART 클라이언트: 타임아웃·재시도(네트워크/5xx만)·상태코드 해석·원본 캐시."""

from __future__ import annotations

import hashlib
import json
import logging
import ssl
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from tenacity import (
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
    wait_none,
)

logger = logging.getLogger(__name__)

BASE_URL = "https://opendart.fss.or.kr/api"

# status 코드: 공식 개발가이드 https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019001
STATUS_OK = "000"
STATUS_UNREGISTERED_KEY = "010"
STATUS_DISABLED_KEY = "011"
STATUS_FORBIDDEN_IP = "012"
STATUS_NO_DATA = "013"
STATUS_NO_FILE = "014"
STATUS_RATE_LIMIT = "020"
STATUS_TOO_MANY_COMPANIES = "021"
STATUS_BAD_VALUE = "100"
STATUS_BAD_ACCESS = "101"
STATUS_MAINTENANCE = "800"
STATUS_UNKNOWN = "900"
STATUS_ACCOUNT_EXPIRED = "901"

STATUS_MESSAGES: dict[str, str] = {
    STATUS_OK: "정상",
    STATUS_UNREGISTERED_KEY: "등록되지 않은 키",
    STATUS_DISABLED_KEY: "사용할 수 없는 키(일시 중지)",
    STATUS_FORBIDDEN_IP: "접근할 수 없는 IP",
    STATUS_NO_DATA: "조회된 데이터 없음",
    STATUS_NO_FILE: "파일이 존재하지 않음",
    STATUS_RATE_LIMIT: "요청 제한 초과(일반적으로 일 20,000건)",
    STATUS_TOO_MANY_COMPANIES: "조회 가능한 회사 개수 초과(최대 100건)",
    STATUS_BAD_VALUE: "필드의 부적절한 값",
    STATUS_BAD_ACCESS: "부적절한 접근",
    STATUS_MAINTENANCE: "시스템 점검으로 서비스 중지",
    STATUS_UNKNOWN: "정의되지 않은 오류",
    STATUS_ACCOUNT_EXPIRED: "계정의 개인정보 보유기간 만료",
}

_AUTH_STATUSES = {
    STATUS_UNREGISTERED_KEY,
    STATUS_DISABLED_KEY,
    STATUS_FORBIDDEN_IP,
    STATUS_ACCOUNT_EXPIRED,
}
_EMPTY_STATUSES = {STATUS_NO_DATA, STATUS_NO_FILE}

NO_DATA_TTL = timedelta(days=1)


class DartError(Exception):
    """DART 클라이언트 오류의 기반 클래스."""


class DartAuthError(DartError):
    """키 오류(미등록/중지/IP 제한/계정 만료)."""

    def __init__(self, status: str, message: str = "") -> None:
        self.status = status
        super().__init__(f"DART 인증 오류 {status}: {message or STATUS_MESSAGES.get(status, '')}")


class DartRateLimitError(DartError):
    """호출 한도 초과(020)."""

    def __init__(self, message: str = "") -> None:
        self.status = STATUS_RATE_LIMIT
        super().__init__(
            f"DART 호출 한도 초과 020: {message or STATUS_MESSAGES[STATUS_RATE_LIMIT]}"
        )


class DartApiError(DartError):
    """그 밖의 DART 상태코드/HTTP 오류."""

    def __init__(self, status: str, message: str = "") -> None:
        self.status = status
        super().__init__(f"DART 오류 {status}: {message or STATUS_MESSAGES.get(status, '')}")


def raise_for_status(status: str, message: str = "") -> None:
    """013/014는 호출부가 처리하므로 제외하고, 000이 아니면 의미 있는 예외로 변환한다."""
    if status in (STATUS_OK, *_EMPTY_STATUSES):
        return
    if status in _AUTH_STATUSES:
        raise DartAuthError(status, message)
    if status == STATUS_RATE_LIMIT:
        raise DartRateLimitError(message)
    raise DartApiError(status, message)


def _is_retryable(exc: BaseException) -> bool:
    """네트워크 오류·타임아웃·HTTP 5xx만 재시도한다."""
    if isinstance(exc, httpx.TransportError):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500


class DartClient:
    """OpenDART REST 클라이언트. 응답 원본을 `data/raw/dart/`에 캐시한다."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        cache_dir: Path | None = None,
        use_cache: bool = True,
        timeout: float = 30.0,
        max_attempts: int = 3,
        retry_wait: float = 1.0,
        no_data_ttl: timedelta = NO_DATA_TTL,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if api_key is None or cache_dir is None:
            from jobbrief.config import get_settings

            settings = get_settings()
            if api_key is None and settings.dart_api_key is not None:
                api_key = settings.dart_api_key.get_secret_value()
            if cache_dir is None:
                cache_dir = settings.raw_dir / "dart"
        if not api_key:
            raise DartAuthError("010", "DART_API_KEY가 설정되지 않았습니다(.env 확인)")
        self._api_key = api_key
        self.cache_dir = cache_dir
        self.use_cache = use_cache
        self.no_data_ttl = no_data_ttl
        self._clock = clock
        # opendart는 중간 인증서를 보내지 않아 certifi 번들만으로는 검증이 실패한다.
        # 검증은 유지하고 OS 인증서 저장소를 쓰는 기본 SSL 컨텍스트를 사용한다.
        self._http = httpx.Client(
            base_url=BASE_URL,
            timeout=timeout,
            transport=transport,
            verify=ssl.create_default_context(),
        )
        self._retrying = Retrying(
            retry=retry_if_exception(_is_retryable),
            stop=stop_after_attempt(max_attempts),
            wait=wait_exponential(multiplier=retry_wait, max=10) if retry_wait > 0 else wait_none(),
            reraise=True,
        )

    # ── 공통 ────────────────────────────────────────────
    def close(self) -> None:
        """HTTP 클라이언트를 닫는다."""
        self._http.close()

    def __enter__(self) -> DartClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _cache_path(self, endpoint: str, params: dict[str, Any], suffix: str) -> Path:
        """캐시 경로. 해시에는 API 키를 넣지 않는다."""
        payload = json.dumps(params, sort_keys=True, ensure_ascii=False, default=str)
        digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()
        return self.cache_dir / endpoint / f"{digest}.{suffix}"

    def _get(self, path: str, params: dict[str, Any]) -> httpx.Response:
        """재시도 정책을 적용한 GET. 4xx는 즉시 DartApiError."""

        def attempt() -> httpx.Response:
            response = self._http.get(path, params={**params, "crtfc_key": self._api_key})
            response.raise_for_status()
            return response

        try:
            return self._retrying(attempt)
        except httpx.HTTPStatusError as exc:
            raise DartApiError(str(exc.response.status_code), "HTTP 오류") from exc
        except httpx.HTTPError as exc:
            raise DartApiError("NETWORK", f"네트워크 오류: {type(exc).__name__}") from exc

    # ── JSON 엔드포인트 ─────────────────────────────────
    def _json(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        """JSON 응답을 반환한다. 013은 {'status': '013'} 그대로 돌려준다(예외 아님)."""
        cache = self._cache_path(endpoint, params, "json")
        if self.use_cache and cache.exists():
            data = json.loads(cache.read_text(encoding="utf-8"))
            if data.get("status") != STATUS_NO_DATA or self._fresh(cache):
                logger.debug("DART 캐시 적중: %s", cache.name)
                return data
        response = self._get(f"/{endpoint}.json", params)
        data = response.json()
        status = str(data.get("status", STATUS_UNKNOWN))
        raise_for_status(status, str(data.get("message", "")))
        if self.use_cache:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data

    def _fresh(self, path: Path) -> bool:
        """013 캐시가 TTL(기본 1일) 안인지."""
        return self._clock() - path.stat().st_mtime < self.no_data_ttl.total_seconds()

    # ── ZIP 엔드포인트 ──────────────────────────────────
    def _zip(self, endpoint: str, params: dict[str, Any]) -> bytes | None:
        """ZIP 응답. 오류는 XML 본문(<result><status>)으로 오므로 해석한다. 파일 없음이면 None."""
        cache = self._cache_path(endpoint, params, "zip")
        if self.use_cache and cache.exists():
            return cache.read_bytes()
        response = self._get(f"/{endpoint}.xml", params)
        content = response.content
        if content[:2] == b"PK":
            if self.use_cache:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_bytes(content)
            return content
        status, message = _parse_error_xml(content)
        if status in _EMPTY_STATUSES:
            return None
        raise_for_status(status, message)
        raise DartApiError(status, "ZIP이 아닌 응답")

    # ── 공개 메서드 ─────────────────────────────────────
    def corp_codes(self) -> bytes:
        """고유번호 전체(corpCode.xml이 든 ZIP 바이트)."""
        data = self._zip("corpCode", {})
        if data is None:
            raise DartApiError(STATUS_NO_FILE)
        return data

    def company(self, corp_code: str) -> dict[str, Any] | None:
        """기업개황. 데이터가 없으면 None."""
        data = self._json("company", {"corp_code": corp_code})
        return None if data.get("status") == STATUS_NO_DATA else data

    def disclosures(
        self,
        corp_code: str,
        bgn_de: str,
        end_de: str,
        pblntf_ty: str | None = None,
    ) -> list[dict[str, Any]]:
        """공시검색(전 페이지). 날짜는 YYYYMMDD."""
        params: dict[str, Any] = {
            "corp_code": corp_code,
            "bgn_de": bgn_de,
            "end_de": end_de,
            "page_count": 100,
        }
        if pblntf_ty:
            params["pblntf_ty"] = pblntf_ty
        rows: list[dict[str, Any]] = []
        page, total_pages = 1, 1
        while page <= total_pages:
            data = self._json("list", {**params, "page_no": page})
            if data.get("status") == STATUS_NO_DATA:
                break
            rows.extend(data.get("list", []))
            total_pages = int(data.get("total_page", 1))
            page += 1
        return rows

    def financial_statements(
        self, corp_code: str, year: int, reprt_code: str = "11011", fs_div: str = "CFS"
    ) -> list[dict[str, Any]]:
        """단일회사 전체 재무제표. 데이터가 없으면 빈 리스트."""
        data = self._json(
            "fnlttSinglAcntAll",
            {
                "corp_code": corp_code,
                "bsns_year": str(year),
                "reprt_code": reprt_code,
                "fs_div": fs_div,
            },
        )
        if data.get("status") == STATUS_NO_DATA:
            return []
        return list(data.get("list", []))

    def document(self, rcept_no: str) -> bytes | None:
        """공시서류 원본 ZIP 바이트(파싱은 Phase 2). 없으면 None."""
        return self._zip("document", {"rcept_no": rcept_no})


def _parse_error_xml(content: bytes) -> tuple[str, str]:
    """`<result><status>..</status><message>..</message></result>`에서 상태를 읽는다."""
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return STATUS_UNKNOWN, "해석할 수 없는 응답"
    return (root.findtext("status") or STATUS_UNKNOWN).strip(), (root.findtext("message") or "")
