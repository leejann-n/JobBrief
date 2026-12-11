"""금액 표기 정리 테스트."""

from __future__ import annotations

from jobbrief.analysis.amounts import find_raw_amounts, format_won, humanize_amounts


def test_million_won_becomes_eok() -> None:
    text = "환율 5% 변동 시 당기손익에 435,059백만원의 영향이 있습니다."
    assert humanize_amounts(text) == "환율 5% 변동 시 당기손익에 약 4,351억 원의 영향이 있습니다."


def test_large_million_won_becomes_jo() -> None:
    assert humanize_amounts("시설투자 52,700,000백만원") == "시설투자 약 52.7조 원"


def test_large_eok_becomes_jo_but_mixed_units_are_kept() -> None:
    assert humanize_amounts("DS 부문은 474,764억원") == "DS 부문은 약 47.5조 원"
    assert humanize_amounts("연구개발비 37조 7,548억원") == "연구개발비 37조 7,548억원"
    assert humanize_amounts("89억원을 유치") == "89억원을 유치"
    assert humanize_amounts("214조7743억원") == "214조7743억원"


def test_small_amounts_are_untouched() -> None:
    assert humanize_amounts("소송가액 50백만원") == "소송가액 50백만원"  # 1억 미만


def test_format_won_rounding() -> None:
    assert format_won(435_059_000_000) == "약 4,351억 원"
    assert format_won(2_000_000_000_000) == "약 2조 원"


def test_find_raw_amounts_flags_leftovers() -> None:
    assert find_raw_amounts("영향 435,059백만원, 매출 약 4,351억 원") == ["435,059백만원"]
    assert find_raw_amounts("약 4,351억 원") == []
