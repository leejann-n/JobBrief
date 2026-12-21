"""최근 공시 조회·우선순위 분류(제목 키워드 규칙)·"요즘 이 회사는" 공시 목록(LLM 없음)."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from datetime import date, datetime, timedelta, timezone
from typing import Any

from jobbrief.data.dart.client import DartClient
from jobbrief.schemas.news import DisclosureItem, NewsDigest, Priority

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
DEFAULT_LIMIT = 12
_PRIORITY_ORDER: dict[Priority, int] = {"high": 0, "normal": 1, "low": 2}

# 제목에서 공백·괄호 머리말을 뺀 문자열에 부분 일치로 적용한다.
DROP_KEYWORDS: tuple[str, ...] = (
    "임원ㆍ주요주주특정증권등소유상황보고서",
    "주식등의대량보유상황보고서",
    "최대주주등소유주식변동신고서",
    "특수관계인",
    "동일인등출자계열회사와의",
    "대규모기업집단현황공시",
    "주주명부폐쇄",
    "일괄신고추가서류",
    "투자설명서",
)
HIGH_KEYWORDS: tuple[str, ...] = (
    "주요사항보고서",
    "결정",
    "영업(잠정)실적",
    "영업실적",
    "조회공시",
    "기타경영사항",
    "합병",
    "분할",
    "영업양수도",
    "소송",
    "최대주주변경",
    "대표이사",
    "감사의견",
    "상장폐지",
    "횡령",
    "배임",
)
NORMAL_KEYWORDS: tuple[str, ...] = (
    "기업설명회",
    "기업가치제고계획",
    "증권발행실적보고서",
    "일괄신고서",
    "증권신고서",
)
LOW_KEYWORDS: tuple[str, ...] = ("사업보고서", "반기보고서", "분기보고서")

_PREFIX_RE = re.compile(r"^(?:\[[^\]]*\])+")
_WS_RE = re.compile(r"\s+")


def normalize_title(report_nm: str) -> str:
    """공시 제목의 공백(끝 공백 포함)을 모두 제거한다."""
    return _WS_RE.sub("", report_nm)


def _base_title(report_nm: str) -> str:
    """`[기재정정]` 같은 머리말까지 뗀 제목."""
    return _PREFIX_RE.sub("", normalize_title(report_nm))


def classify_disclosure(report_nm: str) -> Priority | None:
    """우선순위(high/normal/low). 요약에 쓸모없는 공시는 None(제외).

    `영업(잠정)실적` 같은 괄호는 제목에서 지우지 않고 그대로 비교한다.
    """
    title = _base_title(report_nm)
    if any(k in title for k in DROP_KEYWORDS):
        return None
    if any(k in title for k in LOW_KEYWORDS):
        return "low"
    if any(k in title for k in HIGH_KEYWORDS):
        return "high"
    if any(k in title for k in NORMAL_KEYWORDS):
        return "normal"
    return "normal"


def select_disclosures(
    rows: Sequence[dict[str, Any]], *, limit: int = DEFAULT_LIMIT
) -> list[DisclosureItem]:
    """공시 행을 분류·정리해 우선순위 → 최신순으로 limit건을 고른다.

    같은 제목에 `[기재정정]`본이 있으면 원본은 뺀다. 같은 날 같은 제목은 하나만 남긴다.
    """
    corrected = {
        (_base_title(r["report_nm"]), r.get("flr_nm", ""))
        for r in rows
        if normalize_title(r["report_nm"]).startswith("[기재정정]")
    }
    seen: set[tuple[str, str]] = set()
    items: list[DisclosureItem] = []
    for row in rows:
        report_nm = _WS_RE.sub(" ", row["report_nm"]).strip()
        priority = classify_disclosure(report_nm)
        if priority is None:
            continue
        base = _base_title(report_nm)
        is_correction = normalize_title(report_nm).startswith("[기재정정]")
        if not is_correction and (base, row.get("flr_nm", "")) in corrected:
            continue
        key = (row["rcept_dt"], normalize_title(report_nm))
        if key in seen:
            continue
        seen.add(key)
        items.append(
            DisclosureItem(
                rcept_no=str(row["rcept_no"]),
                report_nm=report_nm,
                rcept_date=datetime.strptime(str(row["rcept_dt"]), "%Y%m%d").date(),
                filer=str(row.get("flr_nm", "")),
                priority=priority,
            )
        )
    items.sort(key=lambda d: (_PRIORITY_ORDER[d.priority], -d.rcept_date.toordinal(), d.rcept_no))
    return items[:limit]


def fetch_recent_disclosures(
    client: DartClient,
    corp_code: str,
    days: int,
    *,
    today: date | None = None,
    limit: int = DEFAULT_LIMIT,
) -> list[DisclosureItem]:
    """최근 `days`일 공시를 조회해 요약 대상만 고른다."""
    today = today or date.today()
    rows = client.disclosures(
        corp_code,
        (today - timedelta(days=days)).strftime("%Y%m%d"),
        today.strftime("%Y%m%d"),
    )
    picked = select_disclosures(rows, limit=limit)
    logger.info("공시 %d건 중 %d건 선택", len(rows), len(picked))
    return picked


def build_disclosure_digest(
    corp_code: str | None,
    *,
    dart_client: DartClient | None,
    days: int,
    today: date | None = None,
) -> NewsDigest:
    """최근 `days`일 공시 목록(최신순). 회사가 특정되지 않았으면 빈 목록."""
    if not corp_code or dart_client is None:
        return NewsDigest(requested_days=days)
    today = today or datetime.now(KST).date()
    picked = fetch_recent_disclosures(dart_client, corp_code, days, today=today)
    newest_first = sorted(picked, key=lambda d: d.rcept_date, reverse=True)
    return NewsDigest(requested_days=days, disclosures=newest_first)
