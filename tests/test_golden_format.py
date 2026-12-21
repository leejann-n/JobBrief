"""골든셋 CSV 형식 검증(외부 호출 없음)."""

from __future__ import annotations

from golden import AMOUNT_FIELDS, load_financial_golden


def test_golden_first_row_is_samsung_2025() -> None:
    rows = load_financial_golden()
    row = rows[0]
    assert (row["corp_code"], row["year"], row["fs_div"]) == ("00126380", 2025, "CFS")
    assert row["unit"] == "KRW"
    assert "감사보고서" in row["source_note"]
    assert all(isinstance(row[f], int) for f in AMOUNT_FIELDS)
    # 원문 단위(백만원) 값이 원으로 정확히 환산되었는지
    assert row["revenue"] == 333_605_938 * 1_000_000
    assert row["total_equity"] == 436_320_337 * 1_000_000


def test_golden_has_unique_keys() -> None:
    keys = [(r["corp_code"], r["year"], r["fs_div"]) for r in load_financial_golden()]
    assert len(keys) == len(set(keys))
