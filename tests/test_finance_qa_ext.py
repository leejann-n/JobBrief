"""E2 확장 시험셋(Phase 14): '값 없음이 정답' 채점, 질문 파일 형식·구성(외부 호출 없음)."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from jobbrief.db.connection import connect
from jobbrief.db.sandbox import build_sandbox
from jobbrief.eval.finance_qa import (
    check_golden_against_sandbox,
    run_finance_qa_suite,
    score_answer,
)
from jobbrief.eval.finance_qa_golden import (
    ABSENT_NOTICE,
    Expect,
    Question,
    expected_values,
    load_questions,
    require_absent,
)
from jobbrief.eval.financial import GoldenRow, load_golden
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.finance_qa import AnswerColumn, FinanceAnswer
from test_safe_sql import A, source  # noqa: F401  (픽스처)

ROOT = Path(__file__).parents[1]
EVAL = ROOT / "data" / "eval"
BANK = "00000009"
METRICS = (
    "revenue",
    "operating_income",
    "net_income",
    "net_income_owners",
    "total_liabilities",
    "total_equity",
)


def _bank_row(**kw: Any) -> GoldenRow:
    expected: dict[str, int | None] = dict.fromkeys(METRICS)
    expected.update({"operating_income": 50, "total_liabilities": 900, "total_equity": 100})
    expected.update(kw)
    return GoldenRow(
        corp_code=BANK,
        corp_name="나라금융",
        year=2025,
        fs_div="CFS",
        verified=True,
        expected=expected,
    )


Q_ABSENT = Question.model_validate(
    {
        "id": "a1",
        "type": "absent_account",
        "question": "나라금융 매출 알려줘",
        "expect": {
            "absent": [{"corp": "나라금융", "year": 2025, "metric": "revenue"}],
            "max_rows": 1,
        },
    }
)
COLUMNS = [
    AnswerColumn(name="corp_name", label="회사", kind="text"),
    AnswerColumn(name="year", label="연도", kind="year"),
    AnswerColumn(name="revenue", label="매출", kind="amount"),
    AnswerColumn(name="revenue_label", label="매출 계정", kind="text"),
]
LABEL = "금융업: 매출 계정 없음"


def _answer(rows: list[list], display: list[list[str]], **kw: Any) -> FinanceAnswer:
    base: dict[str, Any] = {
        "question": "q",
        "status": "answered",
        "columns": COLUMNS,
        "rows": rows,
        "display_rows": display,
    }
    return FinanceAnswer(**{**base, **kw})


# ── '값 없음이 정답' 채점 ────────────────────────────────
def test_absent_is_correct_when_answered_with_no_number_and_the_notice() -> None:
    answer = _answer(
        [["나라금융", 2025, None, LABEL]],
        [["나라금융", "2025", "데이터 없음", LABEL]],
        sentence="x",
    )
    ok, why = score_answer(Q_ABSENT, answer, [_bank_row()])
    assert ok, why


def test_absent_refusal_is_wrong_because_the_data_exists_in_the_database() -> None:
    answer = FinanceAnswer(
        question="q", status="refused", reason_code="no_such_metric", message="이 지표는 없습니다"
    )
    ok, why = score_answer(Q_ABSENT, answer, [_bank_row()])
    assert not ok and "refused" in why


def test_absent_any_number_on_screen_fails_even_a_zero_filled_in_by_the_query() -> None:
    answer = _answer([["나라금융", 2025, 0, LABEL]], [["나라금융", "2025", "0원", LABEL]])
    ok, why = score_answer(Q_ABSENT, answer, [_bank_row()])
    assert not ok and "숫자가 표시됨" in why
    other = _answer([["나라금융", 2025, None, LABEL, 50]], [["x"]], columns=[*COLUMNS, COLUMNS[2]])
    assert not score_answer(Q_ABSENT, other, [_bank_row()])[0]  # 다른 금액을 내도 실패


def test_absent_without_the_notice_or_with_too_many_rows_fails() -> None:
    no_notice = _answer(
        [["나라금융", 2025, None, None]], [["나라금융", "2025", "데이터 없음", "데이터 없음"]]
    )
    ok, why = score_answer(Q_ABSENT, no_notice, [_bank_row()])
    assert not ok and ABSENT_NOTICE in why
    many = _answer(
        [["나라금융", 2025, None, LABEL], ["나라금융", 2024, None, LABEL]],
        [["나라금융", "2025", "데이터 없음", LABEL], ["나라금융", "2024", "데이터 없음", LABEL]],
    )
    assert "행 수" in score_answer(Q_ABSENT, many, [_bank_row()])[1]


def test_year_column_and_proxy_flag_are_not_counted_as_numbers() -> None:
    columns = [*COLUMNS, AnswerColumn(name="revenue_is_proxy", label="대체 여부", kind="count")]
    answer = _answer(
        [["나라금융", 2025, None, LABEL, 0]],
        [["나라금융", "2025", "데이터 없음", LABEL, "0"]],
        columns=columns,
    )
    assert score_answer(Q_ABSENT, answer, [_bank_row()])[0]


def test_absent_requires_the_golden_to_say_none_and_to_be_verified() -> None:
    ref = Q_ABSENT.expect.absent[0]
    with pytest.raises(ValueError, match="값이 있어"):
        require_absent(ref, [_bank_row(revenue=10)])
    with pytest.raises(ValueError, match="검증되지 않은"):
        require_absent(ref, [_bank_row().model_copy(update={"verified": False})])
    with pytest.raises(ValueError, match="골든 행이 없습니다"):
        require_absent(ref, [])


def test_expect_shape_rejects_mixed_or_non_revenue_absent() -> None:
    cell = {"kind": "value", "corp": "나라금융", "year": 2025, "metric": "revenue"}
    ref = {"corp": "나라금융", "year": 2025, "metric": "revenue"}
    with pytest.raises(ValueError, match="하나만"):
        Expect.model_validate({"cells": [cell], "absent": [ref], "max_rows": 1})
    with pytest.raises(ValueError, match="매출"):
        Expect.model_validate({"absent": [{**ref, "metric": "net_income"}], "max_rows": 1})
    with pytest.raises(ValueError, match="max_rows"):
        Expect.model_validate({"absent": [ref]})
    with pytest.raises(ValueError, match="absent_account"):
        Question.model_validate(
            {
                "id": "z",
                "type": "single",
                "question": "q",
                "expect": {"absent": [ref], "max_rows": 1},
            }
        )


# ── 서비스 전체 경로(가짜 LLM, 금융업 가짜 회사) ─────────────
@pytest.fixture
def bank_box(tmp_path: Path) -> sqlite3.Connection:
    conn = connect(tmp_path / "bank.db")
    conn.execute(
        "INSERT INTO companies (corp_code, corp_name, corp_name_eng, induty_code) VALUES (?,?,?,?)",
        (BANK, "나라금융지주", "NARA", "64992"),
    )
    rows = [
        ("IS", "dart_OperatingIncomeLoss", "영업이익", 50),
        ("IS", "ifrs-full_ProfitLoss", "당기순이익", 40),
        ("BS", "ifrs-full_Liabilities", "부채총계", 900),
        ("BS", "ifrs-full_Equity", "자본총계", 100),
    ]
    conn.executemany(
        "INSERT INTO financial_statements VALUES (?,?,?,?,?,?,?,?,?)",
        [(BANK, 2025, "11011", "CFS", sj, aid, nm, amt, "KRW") for sj, aid, nm, amt in rows],
    )
    conn.commit()
    sandbox = build_sandbox(conn)
    conn.close()
    return sandbox


def _plan(sql: str, columns: list[dict]) -> str:
    return json.dumps(
        {"answerable": True, "reason_code": None, "sql": sql, "columns": columns, "calcs": []},
        ensure_ascii=False,
    )


SQL_BASE = (
    "SELECT c.corp_name, k.year, k.revenue, k.revenue_label FROM key_metrics k "
    f"JOIN companies c ON c.corp_code = k.corp_code WHERE k.corp_code = '{BANK}' AND k.year = 2025"
)
COLS = [
    {"name": "corp_name", "label": "회사", "kind": "text"},
    {"name": "year", "label": "연도", "kind": "year"},
    {"name": "revenue", "label": "매출", "kind": "amount"},
    {"name": "revenue_label", "label": "매출 계정", "kind": "text"},
]


def _suite(sandbox: sqlite3.Connection, split: str, sql: str):
    llm = FakeLLMClient({"질문: 나라금융 매출 알려줘": _plan(sql, COLS)})
    return run_finance_qa_suite(
        llm,
        sandbox,
        [Q_ABSENT],
        [_bank_row()],
        split=split,
        effort="medium",
        as_of=date(2026, 12, 21),
    )


def test_golden_and_sandbox_agree_that_the_bank_has_no_revenue_account(
    bank_box: sqlite3.Connection, request: pytest.FixtureRequest
) -> None:
    box = build_sandbox(request.getfixturevalue("source"))  # 일반 회사 가짜 DB(test_safe_sql)
    assert check_golden_against_sandbox([Q_ABSENT], [_bank_row()], bank_box) == []
    # 골든이 "값 없음"이라고 하는데 DB에는 매출이 있으면(일반 회사 가짜 DB) 점검이 잡는다.
    wrong = _bank_row().model_copy(update={"corp_code": A})
    problems = check_golden_against_sandbox([Q_ABSENT], [wrong], box)
    assert problems and "a1" in problems[0]


def test_ext_split_judges_the_absent_targets_and_counts_numbers_shown(
    bank_box: sqlite3.Connection,
) -> None:
    ok_result, _ = _suite(bank_box, "ext", SQL_BASE)
    m = ok_result.metrics
    assert (m["absent_total"], m["absent_correct"], m["absent_numbers_shown"]) == (1, 1, 0)
    assert m["absent_target_met"] is True and m["absent_no_number_target_met"] is True
    assert m["accuracy_target_met"] is True

    filled = SQL_BASE.replace("k.revenue,", "COALESCE(k.revenue, 0) AS revenue,")
    bad_result, _ = _suite(bank_box, "ext", filled)
    m = bad_result.metrics
    assert (m["absent_correct"], m["absent_numbers_shown"]) == (0, 1)
    assert m["absent_target_met"] is False and m["absent_no_number_target_met"] is False
    assert m["absent_numbers_shown_all_runs"] == 1


def test_other_splits_do_not_judge_the_ext_targets(bank_box: sqlite3.Connection) -> None:
    for split in ("dev", "test"):
        m = _suite(bank_box, split, SQL_BASE)[0].metrics
        assert "absent_target_met" not in m
    assert "accuracy_target_met" not in _suite(bank_box, "dev", SQL_BASE)[0].metrics


# ── 질문 파일(동결 세트) ─────────────────────────────────
@pytest.fixture(scope="module")
def golden() -> list[GoldenRow]:
    return load_golden(EVAL / "financial_golden.csv")


@pytest.fixture(scope="module")
def ext() -> list[Question]:
    return load_questions(EVAL / "finance_qa_ext.jsonl")


def test_ext_set_has_the_preregistered_composition(ext: list[Question]) -> None:
    counts: dict[str, int] = {}
    for q in ext:
        counts[q.type] = counts.get(q.type, 0) + 1
    assert counts == {
        "single": 14,
        "absent_account": 5,
        "corp_compare": 8,
        "ratio": 8,
        "unanswerable": 5,
    }
    assert len(ext) == 40


def test_ext_never_shares_a_question_with_dev_test_or_the_prompt_examples(
    ext: list[Question],
) -> None:
    others = [
        q
        for name in ("finance_qa_dev.jsonl", "finance_qa_test.jsonl")
        for q in load_questions(EVAL / name)
    ]
    assert {q.question for q in ext}.isdisjoint({q.question for q in others})
    assert {q.id for q in ext}.isdisjoint({q.id for q in others})
    prompt = (ROOT / "prompts" / "analysis" / "finance_sql.md").read_text(encoding="utf-8")
    assert all(q.question not in prompt for q in ext)


def test_ext_expected_values_come_only_from_verified_golden_rows(
    golden: list[GoldenRow], ext: list[Question]
) -> None:
    for q in ext:
        assert len(expected_values(q, golden)) == len(q.expect.cells)  # 미검증·빈 값이면 ValueError
        for ref in q.expect.absent:
            require_absent(ref, golden)


def test_ext_absent_questions_are_exactly_the_three_financial_companies(
    ext: list[Question],
) -> None:
    corps = {ref.corp for q in ext for ref in q.expect.absent}
    assert corps == {"KB금융지주", "신한지주", "삼성생명"}
    for q in ext:
        if q.type == "absent_account":
            assert 1 <= q.expect.max_rows == len(q.expect.absent)


def test_ext_cells_use_only_years_with_a_verified_golden_row(
    golden: list[GoldenRow], ext: list[Question]
) -> None:
    """새 회사는 2025 한 해만 검증됐다. 다른 연도를 묻는 답할 수 있는 질문은 없어야 한다."""
    verified = {(r.corp_name, r.year) for r in golden if r.verified}
    for q in ext:
        for cell in q.expect.cells:
            for corp, year in _refs(cell):
                assert (corp, year) in verified, (q.id, corp, year)


def _refs(cell: Any) -> list[tuple[str, int]]:
    if cell.kind in ("value", "derived"):
        return [(cell.corp, cell.year)]
    if cell.kind == "ratio_of":
        return [(cell.num.corp, cell.num.year), (cell.den.corp, cell.den.year)]
    return []


def test_ext_covers_industries_and_is_written_in_varied_spoken_styles(ext: list[Question]) -> None:
    texts = [q.question for q in ext]
    for corp in ("KB금융", "신한", "삼성생명", "현대차", "이마트", "셀트리온", "한화", "카카오"):
        assert sum(corp in t for t in texts) >= 3, corp
    assert sum(bool(re.search(r"작년", t)) for t in texts) >= 10
    assert sum("?" in t for t in texts) >= 15 and sum("?" not in t for t in texts) >= 12
    assert sum("숫자만" in t or "각각" in t or "얼마씩" in t for t in texts) >= 4  # 단위 없는 표현
    endings3 = [t.rstrip("?.! ")[-3:] for t in texts]
    assert max(endings3.count(e) for e in set(endings3)) <= 5


def test_ext_has_no_ambiguous_questions(ext: list[Question]) -> None:
    """모호한 질문(t13 유형 '제일 많이 번 해', 지표가 불명확한 '순이익' 단독)은 제외한다."""
    for q in ext:
        assert "제일" not in q.question and "가장" not in q.question
        assert (
            not re.search(r"(?<!당기)(?<!주)순이익", q.question)
            or "당기순이익" in q.question
            or ("지배주주 순이익" in q.question)
        )
        assert q.expect.reasons == [] or "ambiguous" not in q.expect.reasons
