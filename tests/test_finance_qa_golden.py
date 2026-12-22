"""E2 질문 파일과 정답 계산: 형식, 구성, 검증된 골든 행만 사용, 표현 다양성."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from jobbrief.eval.finance_qa_golden import (
    DerivedCell,
    GrowthCell,
    Question,
    RatioOfCell,
    ValueCell,
    YearCell,
    expected_value,
    expected_values,
    load_questions,
)
from jobbrief.eval.financial import GoldenRow, load_golden

EVAL = Path(__file__).parents[1] / "data" / "eval"


@pytest.fixture(scope="module")
def golden() -> list[GoldenRow]:
    return load_golden(EVAL / "financial_golden.csv")


@pytest.fixture(scope="module")
def dev() -> list[Question]:
    return load_questions(EVAL / "finance_qa_dev.jsonl")


@pytest.fixture(scope="module")
def test_set() -> list[Question]:
    return load_questions(EVAL / "finance_qa_test.jsonl")


def _count(questions: list[Question]) -> dict[str, int]:
    out: dict[str, int] = {}
    for q in questions:
        out[q.type] = out.get(q.type, 0) + 1
    return out


def test_sets_have_the_preregistered_composition(
    dev: list[Question], test_set: list[Question]
) -> None:
    assert len(dev) == 12
    assert _count(test_set) == {
        "single": 8,
        "year_compare": 6,
        "corp_compare": 6,
        "ratio": 6,
        "unanswerable": 4,
    }
    assert len(test_set) == 30


def test_dev_and_test_never_share_a_question(dev: list[Question], test_set: list[Question]) -> None:
    """개발용으로 조정한 질문이 시험용에 섞이면 시험 점수가 부풀 수 있다."""
    assert {q.question for q in dev}.isdisjoint({q.question for q in test_set})
    assert {q.id for q in dev}.isdisjoint({q.id for q in test_set})


def test_every_expected_value_comes_from_a_verified_golden_row(
    golden: list[GoldenRow], dev: list[Question], test_set: list[Question]
) -> None:
    for q in [*dev, *test_set]:
        values = expected_values(q, golden)  # 검증 전 행·빈 값이면 ValueError
        assert len(values) == len(q.expect.cells)


def test_expected_values_use_the_services_own_rounding(golden: list[GoldenRow]) -> None:
    samsung_2025 = {r.year: r for r in golden if r.corp_name == "삼성전자"}[2025]
    op, rev = samsung_2025.expected["operating_income"], samsung_2025.expected["revenue"]
    cell = DerivedCell(kind="derived", name="operating_margin", corp="삼성전자", year=2025)
    assert expected_value(cell, golden) == round(op / rev * 100, 2)
    growth = GrowthCell(
        kind="growth", corp="삼성전자", metric="revenue", from_year=2024, to_year=2025
    )
    prev = {r.year: r for r in golden if r.corp_name == "삼성전자"}[2024].expected["revenue"]
    assert expected_value(growth, golden) == round((rev - prev) / prev * 100, 1)
    ratio = RatioOfCell(
        kind="ratio_of",
        num={"corp": "NAVER", "year": 2025, "metric": "net_income"},
        den={"corp": "삼성전자", "year": 2025, "metric": "net_income"},
    )
    assert 0 < expected_value(ratio, golden) < 100
    assert expected_value(YearCell(kind="year", value=2025), golden) == 2025
    assert (
        expected_value(
            ValueCell(kind="value", corp="삼성전자", year=2025, metric="revenue"), golden
        )
        == rev
    )


def test_unverified_golden_rows_are_refused(golden: list[GoldenRow]) -> None:
    # 골든이 전부 검증된 상태여도 가드를 확인하도록, 검증된 행 하나를 미검증으로 바꾼 사본을 쓴다.
    unverified = golden[0].model_copy(update={"verified": False})
    cell = ValueCell(
        kind="value", corp=unverified.corp_name, year=unverified.year, metric="revenue"
    )
    with pytest.raises(ValueError, match="검증되지 않은"):
        expected_value(cell, [unverified])


def test_unanswerable_questions_have_only_reasons_and_answerable_ones_only_cells(
    test_set: list[Question],
) -> None:
    for q in test_set:
        if q.type == "unanswerable":
            assert q.expect.reasons and not q.expect.cells
        else:
            assert q.expect.cells and q.expect.max_rows and not q.expect.reasons


def test_max_rows_allows_the_expected_cells_but_not_a_data_dump(test_set: list[Question]) -> None:
    for q in test_set:
        if q.expect.cells:
            assert 1 <= q.expect.max_rows <= len(q.expect.cells)


def test_questions_are_written_in_varied_spoken_styles(test_set: list[Question]) -> None:
    """질문이 한 틀의 템플릿이 아닌지(구어체·줄임말·상대 연도·단위 없는 표현) 확인한다."""
    texts = [q.question for q in test_set]
    assert sum("삼전" in t for t in texts) >= 8
    assert sum("네이버" in t for t in texts) >= 3 and sum("NAVER" in t for t in texts) >= 2
    assert sum(bool(re.search(r"작년|재작년", t)) for t in texts) >= 5
    assert sum(bool(re.search(r"\b\d{2}년", t)) for t in texts) >= 2  # "23년", "24년"
    assert sum(bool(re.search(r"[?]", t)) for t in texts) >= 10
    assert sum("?" not in t for t in texts) >= 5  # 명령형·명사형 질문도 있어야 한다
    # 같은 끝맺음이 반복되지 않는다(회사명·연도로 시작하는 앞머리는 겹쳐도 자연스러워 보지 않는다).
    # 기준은 파일을 쓴 뒤 실제 분포(2글자 끝맺음 22종, 같은 3글자 끝맺음 최대 3개)를 보고 정했다.
    endings3 = [t.rstrip("?.! ")[-3:] for t in texts]
    assert max(endings3.count(e) for e in set(endings3)) <= 3
    assert len({t.rstrip("?.! ")[-2:] for t in texts}) >= 18


def test_relative_year_words_match_the_fixed_as_of_date(test_set: list[Question]) -> None:
    """ "작년"=2025, "재작년"=2024로 정답을 적었는지(기준일 2026-12-21)."""
    by_text = {q.question: q for q in test_set}
    cell = by_text["삼전 작년 매출 알려줘"].expect.cells[0]
    assert isinstance(cell, ValueCell) and cell.year == 2025
    cell = by_text["재작년 삼성전자 자본총계가 궁금해요"].expect.cells[0]
    assert isinstance(cell, ValueCell) and cell.year == 2024


def test_malformed_question_file_is_rejected_with_the_line_number(tmp_path: Path) -> None:
    bad = tmp_path / "q.jsonl"
    bad.write_text(
        '{"id": "x1", "type": "single", "question": "q", "expect": {"reasons": ["no_rows"]}}\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="q.jsonl:1"):
        load_questions(bad)
