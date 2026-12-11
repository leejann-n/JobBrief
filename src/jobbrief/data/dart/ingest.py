"""기업개황·재무제표를 SQLite에 적재(upsert)한다."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from jobbrief.data.dart.client import DartClient
from jobbrief.db.metrics import BUSINESS_REPORT

logger = logging.getLogger(__name__)

FS_DIV_ORDER = ("CFS", "OFS")  # 연결 우선, 없으면 별도


@dataclass
class IngestResult:
    """적재 결과 요약."""

    corp_code: str
    company_found: bool = False
    years: dict[int, str] = field(default_factory=dict)  # 연도 → 사용한 fs_div
    rows: dict[int, int] = field(default_factory=dict)  # 연도 → 적재 행 수
    missing_years: list[int] = field(default_factory=list)


def latest_report_year(today: date) -> int:
    """사업보고서가 나왔을 가능성이 높은 최근 사업연도(보고서는 3월 말 제출 → 4월부터 전년도)."""
    return today.year - 1 if today.month >= 4 else today.year - 2


def parse_amount(value: Any) -> int | float | None:
    """'1,234'·'-1,234' → int. 빈 값·'-' → None. 소수는 float로 보존(만들어내지 않음)."""
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if text in ("", "-"):
        return None
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return None
    return int(dec) if dec == dec.to_integral_value() else float(dec)


def upsert_company(conn: sqlite3.Connection, corp_code: str, info: dict[str, Any]) -> None:
    """기업개황(company.json) 응답을 companies에 upsert한다."""
    now = datetime.now().isoformat(timespec="seconds")
    values = {
        "corp_name": (info.get("corp_name") or "").strip() or None,
        "corp_name_eng": (info.get("corp_name_eng") or "").strip() or None,
        "stock_code": (info.get("stock_code") or "").strip() or None,
        "ceo_nm": (info.get("ceo_nm") or "").strip() or None,
        "corp_cls": (info.get("corp_cls") or "").strip() or None,
        "induty_code": (info.get("induty_code") or "").strip() or None,
        "est_dt": (info.get("est_dt") or "").strip() or None,
        "adres": (info.get("adres") or "").strip() or None,
        "hm_url": (info.get("hm_url") or "").strip() or None,
    }
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    updates = (
        ", ".join(f"{c} = excluded.{c}" for c in values) + ", updated_at = excluded.updated_at"
    )
    with conn:
        conn.execute(
            f"INSERT INTO companies (corp_code, {cols}, updated_at) VALUES (?, {marks}, ?) "
            f"ON CONFLICT(corp_code) DO UPDATE SET {updates}",
            (corp_code, *values.values(), now),
        )


def upsert_financials(
    conn: sqlite3.Connection,
    corp_code: str,
    year: int,
    fs_div: str,
    rows: list[dict[str, Any]],
    reprt_code: str = BUSINESS_REPORT,
) -> int:
    """fnlttSinglAcntAll 응답 행들을 financial_statements에 upsert. 처리한 행 수를 반환."""
    params = [
        (
            corp_code,
            year,
            reprt_code,
            fs_div,
            r.get("sj_div") or "",
            r.get("account_id") or "",
            r.get("account_nm") or "",
            parse_amount(r.get("thstrm_amount")),
            r.get("currency"),
        )
        for r in rows
    ]
    with conn:
        conn.executemany(
            """
            INSERT INTO financial_statements
              (corp_code, bsns_year, reprt_code, fs_div, sj_div, account_id, account_nm,
               thstrm_amount, currency)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(corp_code, bsns_year, reprt_code, fs_div, sj_div, account_id, account_nm)
            DO UPDATE SET thstrm_amount = excluded.thstrm_amount, currency = excluded.currency
            """,
            params,
        )
    return len(params)


def _fetch_year(
    client: DartClient, corp_code: str, year: int
) -> tuple[str, list[dict[str, Any]]] | None:
    """연결(CFS) 먼저, 없으면 별도(OFS). 둘 다 없으면 None."""
    for fs_div in FS_DIV_ORDER:
        rows = client.financial_statements(corp_code, year, BUSINESS_REPORT, fs_div)
        if rows:
            return fs_div, rows
    return None


def ingest_company(
    corp_code: str,
    years: int = 3,
    *,
    client: DartClient,
    conn: sqlite3.Connection,
    today: date | None = None,
) -> IngestResult:
    """기업개황을 갱신하고 최근 `years`개 사업연도 재무제표를 적재한다.

    시작 연도에 데이터가 없으면 한 해 앞으로 한 번만 이동한 뒤, 거기서 `years`년 구간을
    거슬러 올라간다. 구간 안에서 데이터가 없는 해는 건너뛴다.
    """
    result = IngestResult(corp_code=corp_code)
    info = client.company(corp_code)
    if info is None:
        logger.warning("기업개황 없음: %s", corp_code)
    else:
        upsert_company(conn, corp_code, info)
        result.company_found = True

    start = latest_report_year(today or date.today())
    fetched: dict[int, tuple[str, list[dict[str, Any]]] | None] = {}
    fetched[start] = _fetch_year(client, corp_code, start)
    if fetched[start] is None:
        logger.info("%d년 사업보고서 재무 없음 → %d년부터 시도", start, start - 1)
        start -= 1

    for year in range(start, start - years, -1):
        if year not in fetched:
            fetched[year] = _fetch_year(client, corp_code, year)
        got = fetched[year]
        if got is None:
            result.missing_years.append(year)
            logger.info("%d년 재무제표 없음(건너뜀)", year)
            continue
        fs_div, rows = got
        result.years[year] = fs_div
        result.rows[year] = upsert_financials(conn, corp_code, year, fs_div, rows)
    return result
