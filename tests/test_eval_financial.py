"""E1 재무 평가: 골든 로딩, 채점, 결과 저장(외부 호출 없음)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jobbrief.data.dart.ingest import upsert_company, upsert_financials
from jobbrief.db.connection import connect
from jobbrief.eval.common import SuiteResult, render_table, save_result
from jobbrief.eval.financial import (
    NOT_LOADED,
    GoldenRow,
    evaluate_financial,
    load_golden,
)

HEADER = (
    "corp_code,corp_name,year,fs_div,verified,revenue,operating_income,net_income,"
    "net_income_owners,total_liabilities,total_equity,unit,source_note\n"
)


def _golden_file(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "golden.csv"
    path.write_text(HEADER + body, encoding="utf-8")
    return path


def _api_rows(revenue: int, op: int, net: int, owners: int, liab: int, equity: int) -> list[dict]:
    def row(sj: str, aid: str, nm: str, amount: int) -> dict:
        return {
            "sj_div": sj,
            "account_id": aid,
            "account_nm": nm,
            "thstrm_amount": str(amount),
            "currency": "KRW",
        }

    return [
        row("IS", "ifrs-full_Revenue", "매출액", revenue),
        row("IS", "dart_OperatingIncomeLoss", "영업이익", op),
        row("IS", "ifrs-full_ProfitLoss", "당기순이익", net),
        row(
            "IS", "ifrs-full_ProfitLossAttributableToOwnersOfParent", "지배기업 소유주지분", owners
        ),
        row("BS", "ifrs-full_Liabilities", "부채총계", liab),
        row("BS", "ifrs-full_Equity", "자본총계", equity),
    ]


@pytest.fixture
def conn(tmp_path: Path):
    db = connect(tmp_path / "t.db")
    upsert_company(db, "00000001", {"corp_name": "가나다", "induty_code": "264"})
    upsert_financials(db, "00000001", 2025, "CFS", _api_rows(100, 10, 8, 7, 50, 60))
    yield db
    db.close()


def test_load_golden_blank_amount_means_none(tmp_path: Path) -> None:
    path = _golden_file(tmp_path, "00000001,가나다,2025,CFS,y,,10,8,7,50,60,KRW,메모\n")
    row = load_golden(path)[0]
    assert row.verified is True
    assert row.expected["revenue"] is None
    assert row.expected["operating_income"] == 10


def test_load_golden_rejects_bad_input(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="verified"):
        load_golden(_golden_file(tmp_path, "1,가,2025,CFS,maybe,,,,,,,KRW,\n"))
    with pytest.raises(ValueError, match="원 단위 정수"):
        load_golden(_golden_file(tmp_path, "1,가,2025,CFS,y,1.5억,,,,,,KRW,\n"))
    with pytest.raises(ValueError, match="KRW"):
        load_golden(_golden_file(tmp_path, "1,가,2025,CFS,y,,,,,,,USD,\n"))


def test_load_golden_requires_verified_column(tmp_path: Path) -> None:
    path = tmp_path / "old.csv"
    path.write_text("corp_code,corp_name,year,fs_div\n1,가,2025,CFS\n", encoding="utf-8")
    with pytest.raises(ValueError, match="필수 열"):
        load_golden(path)


def test_all_correct_passes(tmp_path: Path, conn) -> None:
    path = _golden_file(tmp_path, "00000001,가나다,2025,CFS,y,100,10,8,7,50,60,KRW,\n")
    result = evaluate_financial(load_golden(path), conn)
    assert result.metrics["accuracy"] == 1.0
    assert result.metrics["passed"] is True
    assert result.failures == []


def test_mismatch_is_reported_per_metric(tmp_path: Path, conn) -> None:
    path = _golden_file(tmp_path, "00000001,가나다,2025,CFS,y,100,11,8,7,50,60,KRW,\n")
    result = evaluate_financial(load_golden(path), conn)
    assert result.metrics["accuracy"] == pytest.approx(5 / 6, abs=1e-3)
    assert result.metrics["passed"] is False
    assert result.failures == [
        {"case": "가나다-2025", "metric": "operating_income", "expected": 11, "actual": 10}
    ]
    assert result.breakdown["지표별 정확도"]["operating_income"] == 0.0


def test_blank_expected_requires_pipeline_none(tmp_path: Path, conn) -> None:
    """검증된 행의 빈 칸은 None이 정답이므로, 파이프라인이 값을 내면 실패다."""
    path = _golden_file(tmp_path, "00000001,가나다,2025,CFS,y,,10,8,7,50,60,KRW,\n")
    result = evaluate_financial(load_golden(path), conn)
    assert [f["metric"] for f in result.failures] == ["revenue"]
    assert result.failures[0]["expected"] is None


def test_unverified_rows_are_skipped(tmp_path: Path, conn) -> None:
    path = _golden_file(tmp_path, "00000001,가나다,2025,CFS,n,,,,,,,KRW,\n")
    result = evaluate_financial(load_golden(path), conn)
    assert result.metrics["rows_scored"] == 0
    assert result.metrics["rows_skipped_unverified"] == 1
    assert result.metrics["passed"] is False
    assert result.notes


def test_verified_by_column_is_optional_and_aggregated(tmp_path: Path, conn) -> None:
    """검증 주체 열이 없으면 '(미표기)', 있으면 주체별로 정확도·확인 값 수를 따로 센다."""
    plain = evaluate_financial(
        load_golden(_golden_file(tmp_path, "00000001,가나다,2025,CFS,y,100,10,8,7,50,60,KRW,\n")),
        conn,
    )
    assert plain.breakdown["검증 주체별 정확도"] == {"(미표기)": 1.0}

    path = tmp_path / "with_by.csv"
    path.write_text(
        HEADER.rstrip("\n")
        + ",verified_by\n"
        + "00000001,가나다,2025,CFS,y,100,10,8,7,50,60,KRW,,human\n"
        + "00000001,가나다,2025,CFS,y,100,11,8,7,50,60,KRW,,claude\n",
        encoding="utf-8",
    )
    golden = load_golden(path)
    assert [g.verified_by for g in golden] == ["human", "claude"]
    result = evaluate_financial(golden, conn)
    by_verifier = result.breakdown["검증 주체별 정확도"]
    assert by_verifier == {"human": 1.0, "claude": pytest.approx(5 / 6, abs=1e-3)}
    assert result.breakdown["검증 주체별 확인 값 수"] == {"human": 6.0, "claude": 6.0}


def test_year_not_loaded_counts_as_failure(tmp_path: Path, conn) -> None:
    path = _golden_file(tmp_path, "00000001,가나다,2023,CFS,y,1,2,3,4,5,6,KRW,\n")
    result = evaluate_financial(load_golden(path), conn)
    assert result.metrics["accuracy"] == 0.0
    assert {f["actual"] for f in result.failures} == {NOT_LOADED}


def test_fs_div_mismatch_is_reported(tmp_path: Path, conn) -> None:
    path = _golden_file(tmp_path, "00000001,가나다,2025,OFS,y,100,10,8,7,50,60,KRW,\n")
    result = evaluate_financial(load_golden(path), conn)
    assert result.metrics["fs_div_accuracy"] == 0.0
    assert result.failures[0]["metric"] == "fs_div"


def test_save_and_render(tmp_path: Path) -> None:
    result = SuiteResult(
        suite="demo",
        run_date="2026-01-02",
        metrics={"accuracy": 0.5, "passed": False},
        failures=[{"case": "x", "expected": 1, "actual": 2}],
    )
    path = save_result(result, tmp_path)
    assert path.name == "2026-01-02_demo.json"
    assert json.loads(path.read_text(encoding="utf-8"))["suite"] == "demo"
    text = render_table(result)
    assert "accuracy: 0.500" in text and "미달" in text and "case=x" in text


def test_golden_row_case_id() -> None:
    row = GoldenRow(
        corp_code="1", corp_name="가", year=2025, fs_div="CFS", verified=True, expected={}
    )
    assert row.case_id == "가-2025"
