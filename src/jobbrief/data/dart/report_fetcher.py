"""사업보고서 조회·다운로드: 공시검색에서 접수번호를 찾고 본문 XML을 내려받는다."""

from __future__ import annotations

import io
import logging
import re
import zipfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from jobbrief.data.dart.client import DartClient, DartError
from jobbrief.schemas.report import ReportRef

logger = logging.getLogger(__name__)

SEARCH_WINDOW_DAYS = 730  # 정기공시 검색 구간(최신 사업보고서는 보통 1년 안에 있다)
PERIODIC_TYPE = "A"  # 정기공시
# `사업보고서 (2025.12)` / `[기재정정]사업보고서 (2025.12)`.
# 첨부정정·첨부추가·반기·분기는 매칭되지 않는다.
_REPORT_NM_RE = re.compile(r"^(?:\[기재정정\])?사업보고서\s*\((\d{4})\.\d{2}\)\s*$")


class ReportNotFoundError(DartError):
    """사업보고서를 찾지 못했거나 ZIP에 본문이 없다."""


def _to_ref(row: dict[str, Any]) -> ReportRef | None:
    """공시 행이 사업보고서(원본 또는 기재정정)이면 ReportRef, 아니면 None."""
    name = str(row.get("report_nm", "")).strip()
    match = _REPORT_NM_RE.match(name)
    if not match:
        return None
    return ReportRef(
        corp_code=str(row["corp_code"]),
        corp_name=str(row.get("corp_name", "")),
        rcept_no=str(row["rcept_no"]),
        rcept_dt=str(row.get("rcept_dt", "")),
        report_nm=name,
        bsns_year=int(match.group(1)),
    )


def find_business_report_candidates(
    client: DartClient, corp_code: str, *, today: date | None = None
) -> list[ReportRef]:
    """가장 최근 사업연도의 사업보고서 후보를 우선순위 순으로 돌려준다.

    `[기재정정]`본을 접수일 최신순으로 먼저, 원본을 마지막에 둔다. 정정본에 핵심 섹션이
    없을 때 호출부가 다음 후보(원본)로 폴백할 수 있게 하기 위해서다.
    """
    today = today or date.today()
    rows = client.disclosures(
        corp_code,
        (today - timedelta(days=SEARCH_WINDOW_DAYS)).strftime("%Y%m%d"),
        today.strftime("%Y%m%d"),
        PERIODIC_TYPE,
    )
    refs = [ref for row in rows if (ref := _to_ref(row)) is not None]
    if not refs:
        return []
    latest_year = max(r.bsns_year for r in refs)
    same_year = [r for r in refs if r.bsns_year == latest_year]
    return sorted(same_year, key=lambda r: (not r.is_correction, _neg(r.rcept_dt), r.rcept_no))


def _neg(yyyymmdd: str) -> int:
    """접수일 내림차순 정렬용."""
    return -int(yyyymmdd or 0)


def find_latest_business_report(
    client: DartClient, corp_code: str, *, today: date | None = None
) -> ReportRef | None:
    """최신 사업보고서(정정본 우선). 없으면 None."""
    candidates = find_business_report_candidates(client, corp_code, today=today)
    return candidates[0] if candidates else None


def _pick_main_member(names: list[str], rcept_no: str) -> str | None:
    """ZIP 안에서 본문 XML 이름을 고른다. 첨부(`_00760.xml` 등)는 제외한다."""
    xmls = [n for n in names if n.lower().endswith(".xml")]
    exact = [n for n in xmls if Path(n).name == f"{rcept_no}.xml"]
    if exact:
        return exact[0]
    plain = [n for n in xmls if "_" not in Path(n).stem]
    return plain[0] if plain else None


def download_report(client: DartClient, rcept_no: str) -> Path:
    """사업보고서 ZIP을 받아 본문 XML만 풀어 경로를 돌려준다. 이미 풀려 있으면 재사용한다."""
    target_dir = client.cache_dir / "reports" / rcept_no
    target = target_dir / f"{rcept_no}.xml"
    if target.exists():
        return target
    data = client.document(rcept_no)
    if data is None:
        raise ReportNotFoundError(f"접수번호 {rcept_no}의 원본 파일이 없습니다.")
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        member = _pick_main_member(zf.namelist(), rcept_no)
        if member is None:
            raise ReportNotFoundError(f"접수번호 {rcept_no} ZIP에 본문 XML이 없습니다.")
        content = zf.read(member)  # 멤버 이름은 경로로 쓰지 않는다(zip-slip 방지)
    target_dir.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    logger.info("사업보고서 %s 저장: %.1fMB", rcept_no, len(content) / 1e6)
    return target
