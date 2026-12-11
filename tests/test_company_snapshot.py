"""기업 스냅샷 테스트: 임시 DB + FakeLLM."""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path

import pytest

from jobbrief.analysis.company import (
    build_company_snapshot,
    describe_substitutions,
    find_untraceable_numbers,
    format_amount,
    format_financials_table,
    growth_percent,
)
from jobbrief.db.connection import connect
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.company import FinancialYear
from jobbrief.schemas.report import RetrievedChunk

CODE = "00000001"
YEARS = {2023: (100, 10, 8), 2024: (120, 18, 14), 2025: (150, -5, -3)}  # 조 원 기준(매출, 영업, 순)


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    db = connect(tmp_path / "t.db")
    db.execute(
        "INSERT INTO companies (corp_code, corp_name, ceo_nm, est_dt, induty_code, adres, hm_url, "
        "stock_code) VALUES (?,?,?,?,?,?,?,?)",
        (CODE, "가상전자", "홍길동", "19690113", "264", "서울", "http://x.test", "000001"),
    )
    for year, (rev, op, net) in YEARS.items():
        for sj, acc_id, nm, amount in [
            ("IS", "ifrs-full_Revenue", "매출액", rev * 10**12),
            ("IS", "dart_OperatingIncomeLoss", "영업이익", op * 10**12),
            ("IS", "ifrs-full_ProfitLoss", "당기순이익", net * 10**12),
            ("BS", "ifrs-full_Liabilities", "부채총계", 50 * 10**12),
            ("BS", "ifrs-full_Equity", "자본총계", 100 * 10**12),
            ("BS", "ifrs-full_Assets", "자산총계", 150 * 10**12),
        ]:
            db.execute(
                "INSERT INTO financial_statements VALUES (?,?,?,?,?,?,?,?,?)",
                (CODE, year, "11011", "CFS", sj, acc_id, nm, amount, "KRW"),
            )
    db.commit()
    return db


def _fy(year: int, revenue: int | None, op: int | None = None, **kw) -> FinancialYear:
    return FinancialYear(year=year, fs_div="CFS", revenue=revenue, operating_income=op, **kw)


def test_format_amount_units() -> None:
    assert format_amount(300_870_000_000_000) == "300.87조 원"
    assert format_amount(2_750_000_000) == "28억 원"
    assert format_amount(12_345) == "12,345원"
    assert format_amount(None) == "데이터 없음"


def test_growth_percent_rules() -> None:
    assert growth_percent(120, 100) == 20.0
    assert growth_percent(80, 100) == -20.0
    assert growth_percent(10, 0) is None
    assert growth_percent(10, -5) is None  # 전기 적자는 증감률 산출 불가
    assert growth_percent(None, 100) is None


def test_table_is_ascending_and_growth_computed_by_code() -> None:
    table = format_financials_table([_fy(2025, 150, 10), _fy(2024, 100, 5)])
    lines = table.splitlines()
    assert lines[0].index("2024년") < lines[0].index("2025년")
    growth = next(line for line in lines if line.startswith("| 매출 증감률"))
    assert "+50.0%" in growth and "데이터 없음" in growth  # 첫 해는 비교 불가
    assert format_financials_table([]) == "데이터 없음"


def test_substitutions_text() -> None:
    proxy = _fy(2024, 100, revenue_is_proxy=True, revenue_label="영업수익")
    none_fin = _fy(2025, None, revenue_label="금융업: 매출 계정 없음")
    assert describe_substitutions([_fy(2023, 1)]) == "없음"
    assert "2024년 매출액은 '영업수익' 기준" in describe_substitutions([proxy, none_fin])
    assert "금융업: 매출 계정 없음" in describe_substitutions([proxy, none_fin])


def test_untraceable_numbers_tolerates_rounding() -> None:
    table = "| 매출액 | 300.87조 원 | 2025년 |\n| 영업이익률 | 12.4% |"
    assert find_untraceable_numbers("매출은 약 301조 원, 영업이익률 12%", table) == []
    assert find_untraceable_numbers("매출은 500조 원", table) == ["500"]


def test_untraceable_numbers_splits_yyyymmdd_dates() -> None:
    source = '| 매출액 | 100조 원 |\n{"설립일": "19671229", "업종코드": "30121"}'
    assert find_untraceable_numbers("1967년 12월 29일에 설립되었고 매출은 100조 원", source) == []
    # 개황에 없는 날짜는 여전히 걸러진다
    assert find_untraceable_numbers("3월 15일에 설립", source) == ["15"]


def test_snapshot_uses_db_and_llm_once(conn: sqlite3.Connection) -> None:
    llm = FakeLLMClient(
        [
            json.dumps(
                {"summary": "매출이 150조 원으로 늘었습니다.", "talking_points": ["포인트1", " "]}
            )
        ]
    )
    snap = build_company_snapshot(CODE, llm=llm, conn=conn)
    assert snap.available and snap.fs_basis == "CFS"
    assert [f.year for f in snap.financials] == [2025, 2024, 2023]
    assert snap.talking_points == ["포인트1"]
    assert snap.profile["회사명"] == "가상전자" and snap.profile["상장"] == "상장"
    assert len(llm.calls) == 1
    user = llm.calls[0][1]
    assert "+25.0%" in user  # 2025 매출 증감률(120→150)은 코드가 계산해 전달
    assert "연결재무제표" in user


def test_snapshot_warns_on_untraceable_number(
    conn: sqlite3.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    llm = FakeLLMClient([json.dumps({"summary": "매출은 999조 원입니다.", "talking_points": []})])
    with caplog.at_level(logging.WARNING):
        build_company_snapshot(CODE, llm=llm, conn=conn)
    assert any("999" in r.message for r in caplog.records)


def test_snapshot_without_data_makes_no_llm_call(conn: sqlite3.Connection) -> None:
    llm = FakeLLMClient([])
    assert build_company_snapshot(None, llm=llm, conn=conn).available is False
    missing = build_company_snapshot("99999999", llm=llm, conn=conn)
    assert missing.available is False and missing.financials == []
    assert llm.calls == []


class _OverviewRetriever:
    def retrieve_overview(self, corp_code: str) -> list[RetrievedChunk]:
        return [
            RetrievedChunk(
                chunk_id="2026:1:0",
                text="당사는 반도체와 가전을 생산합니다.",
                corp_code=corp_code,
                corp_name="가상전자",
                rcept_no="2026",
                rcept_dt="20260310",
                bsns_year=2025,
                section_path="II. 사업의 내용 > 1. 사업의 개요",
                score=0.9,
            )
        ]


def _overview_llm(ids: list[str]) -> FakeLLMClient:
    return FakeLLMClient(
        [
            json.dumps(
                {
                    "business_overview": "반도체와 가전을 만드는 회사입니다. 두 부문으로 나뉩니다.",
                    "overview_chunk_ids": ids,
                    "summary": "실적이 늘었습니다.",
                    "talking_points": ["포인트"],
                }
            )
        ]
    )


def test_snapshot_business_overview_with_citation(conn: sqlite3.Connection) -> None:
    llm = _overview_llm(["2026:1:0", "bogus"])
    snap = build_company_snapshot(CODE, llm=llm, conn=conn, retriever=_OverviewRetriever())
    assert snap.business_overview.startswith("반도체와 가전")
    assert [c.ref for c in snap.overview_citations] == ["2026:1:0"]
    user = llm.calls[0][1]
    assert "[2026:1:0]" in user and "업종코드" not in user  # 개황의 업종코드는 프롬프트에 안 보낸다
    assert snap.profile["업종코드"] == "264"  # 저장된 개황에는 남아 있다


def test_snapshot_drops_overview_without_valid_citation(conn: sqlite3.Connection) -> None:
    snap = build_company_snapshot(
        CODE, llm=_overview_llm(["bogus"]), conn=conn, retriever=_OverviewRetriever()
    )
    assert snap.business_overview == "" and snap.overview_citations == []
    assert snap.summary == "실적이 늘었습니다."  # 재무 요약은 유지


def test_snapshot_without_retriever_has_no_overview(conn: sqlite3.Connection) -> None:
    llm = _overview_llm([])
    snap = build_company_snapshot(CODE, llm=llm, conn=conn)
    assert snap.business_overview == "" and "(없음)" in llm.calls[0][1]
