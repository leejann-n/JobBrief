"""ingest_company: 연도 선택, CFS→OFS 폴백, 재적재."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from jobbrief.data.dart.ingest import ingest_company, latest_report_year
from jobbrief.db.connection import connect

FIXTURES = Path(__file__).parent / "fixtures" / "dart"
ROWS = json.loads((FIXTURES / "fnltt_manufacturer.json").read_text(encoding="utf-8"))["list"]
COMPANY = json.loads((FIXTURES / "company_bank.json").read_text(encoding="utf-8"))


class FakeClient:
    """(year, fs_div) → rows 매핑으로 응답하는 가짜 DartClient."""

    def __init__(self, available: dict[tuple[int, str], list[dict[str, Any]]]) -> None:
        self.available = available
        self.calls: list[tuple[int, str]] = []

    def company(self, corp_code: str) -> dict[str, Any]:
        return COMPANY

    def financial_statements(
        self, corp_code: str, year: int, reprt_code: str = "11011", fs_div: str = "CFS"
    ) -> list[dict[str, Any]]:
        self.calls.append((year, fs_div))
        return self.available.get((year, fs_div), [])


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    return connect(tmp_path / "t.db")


def test_latest_report_year() -> None:
    assert latest_report_year(date(2026, 12, 11)) == 2025
    assert latest_report_year(date(2026, 4, 1)) == 2025
    assert latest_report_year(date(2026, 3, 31)) == 2024


def test_ingest_three_years_cfs(conn: sqlite3.Connection) -> None:
    client = FakeClient({(y, "CFS"): ROWS for y in (2025, 2024, 2023)})
    res = ingest_company("00688996", 3, client=client, conn=conn, today=date(2026, 12, 11))  # type: ignore[arg-type]
    assert res.years == {2025: "CFS", 2024: "CFS", 2023: "CFS"}
    assert res.company_found and not res.missing_years
    assert conn.execute("SELECT induty_code FROM companies").fetchone()[0] == "64992"


def test_ofs_fallback_when_no_cfs(conn: sqlite3.Connection) -> None:
    client = FakeClient({(2025, "OFS"): ROWS, (2024, "CFS"): ROWS})
    res = ingest_company("00688996", 2, client=client, conn=conn, today=date(2026, 12, 11))  # type: ignore[arg-type]
    assert res.years == {2025: "OFS", 2024: "CFS"}
    assert (2025, "CFS") in client.calls and (2025, "OFS") in client.calls


def test_shifts_back_one_year_when_start_year_missing(conn: sqlite3.Connection) -> None:
    client = FakeClient({(y, "CFS"): ROWS for y in (2024, 2023, 2022)})
    res = ingest_company("00688996", 3, client=client, conn=conn, today=date(2026, 12, 11))  # type: ignore[arg-type]
    assert sorted(res.years) == [2022, 2023, 2024]
    assert client.calls.count((2025, "CFS")) == 1  # 시작 연도는 한 번만 시도


def test_missing_year_inside_window_is_skipped(conn: sqlite3.Connection) -> None:
    client = FakeClient({(2025, "CFS"): ROWS, (2023, "CFS"): ROWS})
    res = ingest_company("00688996", 3, client=client, conn=conn, today=date(2026, 12, 11))  # type: ignore[arg-type]
    assert sorted(res.years) == [2023, 2025]
    assert res.missing_years == [2024]


def test_reingest_does_not_duplicate_rows(conn: sqlite3.Connection) -> None:
    client = FakeClient({(2025, "CFS"): ROWS})
    for _ in range(2):
        ingest_company("00688996", 1, client=client, conn=conn, today=date(2026, 12, 11))  # type: ignore[arg-type]
    assert conn.execute("SELECT COUNT(*) FROM financial_statements").fetchone()[0] == len(ROWS)
