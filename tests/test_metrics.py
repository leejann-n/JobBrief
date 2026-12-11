"""계정 매칭·금융업 처리·비율 계산·get_key_metrics."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from jobbrief.data.dart.ingest import parse_amount, upsert_company, upsert_financials
from jobbrief.db.connection import connect, connect_readonly
from jobbrief.db.metrics import (
    build_financial_year,
    find_account,
    get_key_metrics,
    is_financial_industry,
    is_standard_account_id,
    normalize_account_name,
    ratio_percent,
)

FIXTURES = Path(__file__).parent / "fixtures" / "dart"


def _rows(name: str) -> list[dict]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))["list"]


def _tuples(name: str):
    return [
        (r["sj_div"], r["account_id"], r["account_nm"], parse_amount(r["thstrm_amount"]))
        for r in _rows(name)
    ]


# ── 보조 함수 ──────────────────────────────────────────
def test_is_standard_account_id() -> None:
    assert is_standard_account_id("ifrs-full_Revenue")
    assert is_standard_account_id("dart_OperatingIncomeLoss")
    assert not is_standard_account_id("-표준계정코드 미사용-")
    assert not is_standard_account_id("")
    assert not is_standard_account_id(None)


def test_is_financial_industry() -> None:
    assert is_financial_industry("64992")
    assert is_financial_industry("65110")
    assert is_financial_industry("66")
    assert not is_financial_industry("264")
    assert not is_financial_industry(None)


def test_normalize_account_name() -> None:
    assert normalize_account_name("Ⅰ. 매 출 액") == "매출액"
    assert normalize_account_name(" 영업이익 ") == "영업이익"


def test_ratio_percent_edge_cases() -> None:
    assert ratio_percent(10, 200) == 5.0
    assert ratio_percent(10, 0) is None
    assert ratio_percent(None, 100) is None
    assert ratio_percent(10, None) is None
    assert ratio_percent(0, 100) == 0.0


def test_parse_amount() -> None:
    assert parse_amount("1,234") == 1234
    assert parse_amount("-1,234") == -1234
    assert parse_amount("-") is None
    assert parse_amount("") is None
    assert parse_amount(None) is None
    assert parse_amount("1,234.5") == 1234.5


# ── 매칭 규칙 ──────────────────────────────────────────
def test_name_match_is_exact_not_substring() -> None:
    from jobbrief.db.metrics import OPERATING_INCOME

    rows = [("IS", "-표준계정코드 미사용-", "신용손실충당금 반영전 영업이익", 999)]
    assert find_account(rows, ("IS",), OPERATING_INCOME) is None


def test_nonstandard_id_falls_back_to_name() -> None:
    from jobbrief.db.metrics import OPERATING_INCOME

    rows = [("IS", "-표준계정코드 미사용-", "영업이익", 123)]
    assert find_account(rows, ("IS",), OPERATING_INCOME) == (123, "영업이익")


def test_nonstandard_id_equal_to_candidate_is_not_used() -> None:
    from jobbrief.db.metrics import Rule

    rule = Rule(ids=("-표준계정코드 미사용-",), names=())
    assert find_account([("IS", "-표준계정코드 미사용-", "x", 1)], ("IS",), rule) is None


def test_is_preferred_over_cis() -> None:
    from jobbrief.db.metrics import NET_INCOME

    rows = [
        ("CIS", "ifrs-full_ProfitLoss", "당기순이익", 2),
        ("IS", "ifrs-full_ProfitLoss", "당기순이익", 1),
    ]
    assert find_account(rows, ("IS", "CIS"), NET_INCOME) == (1, "당기순이익")


# ── 일반 제조업 ─────────────────────────────────────────
def test_manufacturer_metrics() -> None:
    fy = build_financial_year(2025, "CFS", _tuples("fnltt_manufacturer.json"))
    assert fy.revenue == 2_000_000 and not fy.revenue_is_proxy
    assert fy.revenue_label == "수익(매출액)"
    assert fy.operating_income == 200_000  # '반영전 영업이익'(999)에 속지 않는다
    assert fy.net_income == 150_000
    assert fy.net_income_owners == 140_000
    assert (fy.total_assets, fy.total_liabilities, fy.total_equity) == (1_000_000, 400_000, 600_000)
    assert fy.operating_margin == 10.0
    assert fy.debt_ratio == pytest.approx(66.67)
    assert fy.net_interest_income is None


def test_nonfinancial_holding_falls_back_to_operating_revenue() -> None:
    rows = [
        ("IS", "-표준계정코드 미사용-", "영업수익", 500),
        ("IS", "dart_OperatingIncomeLoss", "영업이익", 100),
    ]
    fy = build_financial_year(2025, "CFS", rows, financial=False)
    assert fy.revenue == 500 and fy.revenue_is_proxy and fy.revenue_label == "영업수익"
    assert fy.operating_margin == 20.0


def test_general_revenue_wins_over_operating_revenue() -> None:
    rows = [
        ("IS", "ifrs-full_Revenue", "매출액", 1000),
        ("IS", "-표준계정코드 미사용-", "영업수익", 5),
    ]
    fy = build_financial_year(2025, "CFS", rows, financial=False)
    assert fy.revenue == 1000 and not fy.revenue_is_proxy


def test_missing_revenue_nonfinancial_is_none() -> None:
    fy = build_financial_year(2025, "CFS", [("IS", "dart_OperatingIncomeLoss", "영업이익", 1)])
    assert fy.revenue is None and fy.operating_margin is None and fy.revenue_label is None


def test_zero_equity_gives_none_debt_ratio() -> None:
    rows = [
        ("BS", "ifrs-full_Liabilities", "부채총계", 10),
        ("BS", "ifrs-full_Equity", "자본총계", 0),
    ]
    assert build_financial_year(2025, "CFS", rows).debt_ratio is None


# ── 금융업 ─────────────────────────────────────────────
def test_bank_without_total_revenue_account() -> None:
    fy = build_financial_year(2025, "CFS", _tuples("fnltt_bank.json"), financial=True)
    assert fy.revenue is None and fy.operating_margin is None
    assert not fy.revenue_is_proxy
    assert fy.revenue_label == "금융업: 매출 계정 없음"
    assert fy.operating_income == 8_517_711_000_000  # '반영전 영업이익'이 아님
    assert fy.net_income == 5_840_715_000_000
    assert fy.net_income_owners == 5_833_162_000_000
    assert fy.net_interest_income == 13_073_093_000_000


def test_financial_with_total_revenue_account_is_proxy() -> None:
    rows = [
        ("IS", "-표준계정코드 미사용-", "영업수익", 1000),
        ("IS", "dart_OperatingIncomeLoss", "영업이익", 100),
        ("CIS", "ifrs-full_InterestRevenueExpense", "순이자손익", 7),
    ]
    fy = build_financial_year(2025, "CFS", rows, financial=True)
    assert fy.revenue == 1000 and fy.revenue_is_proxy and fy.revenue_label == "영업수익"
    assert fy.operating_margin == 10.0
    assert fy.net_interest_income == 7


def test_financial_ignores_individual_revenue_items() -> None:
    rows = [
        ("CIS", "ifrs-full_InsuranceRevenue", "보험수익", 10),
        ("CIS", "ifrs-full_RevenueFromInterest", "이자수익", 20),
    ]
    assert build_financial_year(2025, "CFS", rows, financial=True).revenue is None


def test_net_interest_income_only_for_financial() -> None:
    rows = [("CIS", "ifrs-full_InterestRevenueExpense", "순이자손익", 7)]
    assert build_financial_year(2025, "CFS", rows, financial=False).net_interest_income is None


# ── DB 경유 ─────────────────────────────────────────────
@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    return connect(tmp_path / "t.db")


def test_upsert_is_idempotent(conn: sqlite3.Connection) -> None:
    rows = _rows("fnltt_manufacturer.json")
    upsert_financials(conn, "00000001", 2025, "CFS", rows)
    upsert_financials(conn, "00000001", 2025, "CFS", rows)
    count = conn.execute("SELECT COUNT(*) FROM financial_statements").fetchone()[0]
    assert count == len(rows)


def test_upsert_updates_amount(conn: sqlite3.Connection) -> None:
    rows = _rows("fnltt_manufacturer.json")
    upsert_financials(conn, "00000001", 2025, "CFS", rows)
    rows[0] = {**rows[0], "thstrm_amount": "5"}
    upsert_financials(conn, "00000001", 2025, "CFS", rows)
    amount = conn.execute(
        "SELECT thstrm_amount FROM financial_statements WHERE account_id='ifrs-full_Assets'"
    ).fetchone()[0]
    assert amount == 5


def test_get_key_metrics_prefers_cfs_and_flags_financial(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    info = json.loads((FIXTURES / "company_bank.json").read_text(encoding="utf-8"))
    upsert_company(conn, "00688996", info)
    upsert_financials(conn, "00688996", 2025, "CFS", _rows("fnltt_bank.json"))
    upsert_financials(
        conn,
        "00688996",
        2025,
        "OFS",
        [{**r, "thstrm_amount": "1"} for r in _rows("fnltt_bank.json")],
    )
    result = get_key_metrics("00688996", 3, conn)
    assert len(result) == 1 and result[0].fs_div == "CFS"
    assert result[0].revenue_label == "금융업: 매출 계정 없음"
    assert result[0].net_interest_income == 13_073_093_000_000


def test_get_key_metrics_falls_back_to_ofs_and_orders_desc(conn: sqlite3.Connection) -> None:
    rows = _rows("fnltt_manufacturer.json")
    upsert_financials(conn, "00000001", 2024, "OFS", rows)
    upsert_financials(conn, "00000001", 2025, "CFS", rows)
    result = get_key_metrics("00000001", 3, conn)
    assert [(m.year, m.fs_div) for m in result] == [(2025, "CFS"), (2024, "OFS")]


def test_connect_readonly_rejects_writes(conn: sqlite3.Connection, tmp_path: Path) -> None:
    conn.close()
    ro = connect_readonly(tmp_path / "t.db")
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("INSERT INTO companies (corp_code) VALUES ('x')")
    ro.close()


def test_connect_readonly_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        connect_readonly(tmp_path / "none.db")
