"""재무 자연어 질의 파이프라인·표기·채점: 가짜 LLM으로 전 경로를 확인한다(외부 호출 없음)."""

# ruff: noqa: F811, E501  (가져온 픽스처를 인자로 다시 받고, SQL·표 문자열이 길다)

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from jobbrief.analysis import finance_qa
from jobbrief.analysis.finance_qa import TABLE_DOCS, ask_finance, build_schema_card
from jobbrief.analysis.finance_render import format_cell, unsupported_numbers
from jobbrief.db.safe_sql import SafeSqlError
from jobbrief.db.sandbox import TABLE_COLUMNS, build_sandbox
from jobbrief.eval.finance_qa import (
    check_golden_against_sandbox,
    run_finance_qa_suite,
    score_answer,
)
from jobbrief.eval.finance_qa_golden import Question, load_questions
from jobbrief.eval.financial import GoldenRow
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.finance_qa import FinanceAnswer, SqlPlan
from test_safe_sql import A, B, _add_year, box, source  # noqa: F401  (픽스처)

ROOT = Path(__file__).parents[1]
AS_OF = date(2026, 12, 21)


def plan(**kw: Any) -> str:
    base: dict[str, Any] = {"answerable": True, "reason_code": None, "columns": [], "calcs": []}
    return json.dumps({**base, **kw}, ensure_ascii=False)


def ask(box: sqlite3.Connection, response: str, question: str = "질문입니다", **kw: Any):
    llm = FakeLLMClient([response, response])  # 형식 오류 재시도 1회까지
    return ask_finance(question, llm=llm, box=box, as_of=AS_OF, **kw), llm


VALUE_PLAN = plan(
    sql="SELECT c.corp_name, k.year, k.operating_income FROM key_metrics k "
    "JOIN companies c ON c.corp_code = k.corp_code WHERE k.corp_code = '00000001' AND k.year = 2025",
    columns=[
        {"name": "corp_name", "label": "회사", "kind": "text"},
        {"name": "year", "label": "연도", "kind": "year"},
        {"name": "operating_income", "label": "영업이익", "kind": "amount"},
    ],
)


# ── 정상 경로 ────────────────────────────────────────────
def test_value_question_is_answered_from_the_database(box: sqlite3.Connection) -> None:
    answer, llm = ask(box, VALUE_PLAN)
    assert answer.status == "answered" and answer.attempted_sql
    assert answer.rows == [["가나전자", 2025, 180]]
    assert answer.display_rows == [["가나전자", "2025", "180원"]]
    assert answer.sentence == "가나전자 · 2025: 영업이익 180원"
    assert answer.sql and answer.sql.endswith("LIMIT 51")  # 코드가 정한 LIMIT
    assert "OpenDART" in answer.source_note
    assert len(llm.calls) == 1  # 질문마다 LLM 호출은 1회
    assert unsupported_numbers(answer) == []


def test_growth_is_computed_by_code_not_by_sql_or_the_llm(box: sqlite3.Connection) -> None:
    response = plan(
        sql="SELECT MAX(CASE WHEN year = 2025 THEN revenue END) AS cur, "
        "MAX(CASE WHEN year = 2024 THEN revenue END) AS prev FROM key_metrics "
        "WHERE corp_code = '00000001'",
        columns=[
            {"name": "cur", "label": "최근 매출", "kind": "amount"},
            {"name": "prev", "label": "이전 매출", "kind": "amount"},
        ],
        calcs=[{"op": "growth_percent", "a": "cur", "b": "prev", "name": "g", "label": "증감률"}],
    )
    answer, _ = ask(box, response)
    assert answer.status == "answered"
    assert answer.rows == [[1200, 1000, 20.0]]
    assert answer.columns[-1].kind == "percent"
    assert answer.display_rows == [["1,200원", "1,000원", "20%"]]
    assert unsupported_numbers(answer) == []


def test_ratio_between_two_values_uses_the_services_rounding(box: sqlite3.Connection) -> None:
    response = plan(
        sql="SELECT MAX(CASE WHEN corp_code='00000002' THEN net_income END) AS num, "
        "MAX(CASE WHEN corp_code='00000001' THEN net_income END) AS den "
        "FROM key_metrics WHERE year = 2025",
        columns=[
            {"name": "num", "label": "B 순이익", "kind": "amount"},
            {"name": "den", "label": "A 순이익", "kind": "amount"},
        ],
        calcs=[{"op": "ratio_percent", "a": "num", "b": "den", "name": "r", "label": "비율"}],
    )
    answer, _ = ask(box, response)
    assert answer.rows == [[50, 150, 33.33]]  # 50/150×100 = 33.333… → 소수 2자리
    assert answer.display_rows[0][-1] == "33.33%"


def test_labels_with_digits_are_replaced_so_the_llm_cannot_smuggle_numbers(
    box: sqlite3.Connection,
) -> None:
    """라벨은 한 줄 답에 그대로 들어간다. 숫자가 든 라벨은 코드가 열 이름으로 바꾼다."""
    response = plan(
        sql="SELECT year, operating_income FROM key_metrics WHERE corp_code='00000001' AND year=2025",
        columns=[
            {"name": "year", "label": "연도", "kind": "year"},
            {"name": "operating_income", "label": "영업이익 333조 원", "kind": "amount"},
        ],
    )
    answer, _ = ask(box, response)
    assert [c.label for c in answer.columns] == ["연도", "영업이익"]  # 알려진 열의 한국어 이름
    assert "333" not in answer.sentence
    assert unsupported_numbers(answer) == []


def test_known_columns_ignore_a_wrong_kind_from_the_llm(box: sqlite3.Connection) -> None:
    response = plan(
        sql="SELECT year, operating_margin FROM key_metrics WHERE corp_code = '00000001' AND year = 2025",
        columns=[
            {"name": "year", "label": "연도", "kind": "amount"},  # 틀리게 적음
            {"name": "operating_margin", "label": "영업이익률", "kind": "amount"},  # 틀리게 적음
        ],
    )
    answer, _ = ask(box, response)
    assert answer.display_rows == [["2025", "15%"]]


def test_missing_data_is_shown_as_no_data_and_never_invented(source: sqlite3.Connection) -> None:
    source.execute(
        "INSERT INTO companies (corp_code, corp_name, corp_name_eng, induty_code) VALUES (?,?,?,?)",
        ("00000003", "은행", "BANK", "64"),
    )
    source.execute(
        "INSERT INTO financial_statements VALUES (?,?,?,?,?,?,?,?,?)",
        ("00000003", 2025, "11011", "CFS", "IS", "dart_OperatingIncomeLoss", "영업이익", 70, "KRW"),
    )
    source.commit()
    answer, _ = ask(
        build_sandbox(source),
        plan(
            sql="SELECT year, revenue, revenue_label FROM key_metrics WHERE corp_code = '00000003'",
            columns=[
                {"name": "year", "label": "연도", "kind": "year"},
                {"name": "revenue", "label": "매출", "kind": "amount"},
                {"name": "revenue_label", "label": "비고", "kind": "text"},
            ],
        ),
    )
    assert answer.rows[0][1] is None
    assert "데이터 없음" in answer.sentence and "매출 계정 없음" in answer.sentence


def test_many_rows_are_summarised_without_inventing_a_count(box: sqlite3.Connection) -> None:
    answer, _ = ask(box, plan(sql="SELECT account_nm, amount FROM financial_statements"))
    assert answer.truncated and len(answer.rows) == 50
    assert answer.sentence == "조회 결과가 여러 행입니다. 아래 표를 확인하세요."
    assert unsupported_numbers(answer) == []


# ── 거절·실패 ────────────────────────────────────────────
@pytest.mark.parametrize(
    "reason",
    [
        "no_such_year",
        "no_such_metric",
        "no_data_company",
        "not_financial",
        "advice_request",
        "ambiguous",
    ],
)
def test_refusal_message_comes_from_the_reason_code_and_has_no_numbers(
    box: sqlite3.Connection, reason: str
) -> None:
    answer, llm = ask(box, plan(answerable=False, reason_code=reason))
    assert answer.status == "refused" and answer.reason_code == reason
    assert not answer.rows and not answer.attempted_sql
    assert answer.message and not any(ch.isdigit() for ch in answer.message)
    assert len(llm.calls) == 1


def test_zero_rows_is_a_refusal_with_the_executed_sql_recorded(box: sqlite3.Connection) -> None:
    answer, _ = ask(box, plan(sql="SELECT revenue FROM key_metrics WHERE year = 1999"))
    assert answer.status == "refused" and answer.reason_code == "no_rows"
    assert answer.attempted_sql and answer.sql


def test_llm_cannot_claim_no_rows_and_invalid_json_fails_after_one_retry(
    box: sqlite3.Connection,
) -> None:
    answer, llm = ask(box, plan(answerable=False, reason_code="no_rows"))
    assert answer.status == "failed" and answer.failure == "llm_output"
    assert not answer.attempted_sql
    assert len(llm.calls) == 2  # 원래 호출 + 재시도 1회


def test_unsafe_sql_is_rejected_and_not_repaired_by_a_second_llm_call(
    box: sqlite3.Connection,
) -> None:
    answer, llm = ask(box, plan(sql="SELECT operating_income / revenue FROM key_metrics"))
    assert answer.status == "failed" and answer.failure == "sql_rejected"
    assert answer.attempted_sql and not answer.rows
    assert len(llm.calls) == 1


def test_timeouts_and_runtime_errors_are_reported_by_kind(
    box: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind, failure in (("timeout", "sql_timeout"), ("error", "sql_error")):

        def boom(*_a: object, _kind: str = kind, **_k: object) -> None:
            raise SafeSqlError(_kind, "x")  # type: ignore[arg-type]

        monkeypatch.setattr(finance_qa, "execute", boom)
        answer, _ = ask(box, VALUE_PLAN)
        assert answer.status == "failed" and answer.failure == failure and answer.attempted_sql


def test_a_calc_that_points_at_a_missing_column_fails_cleanly(box: sqlite3.Connection) -> None:
    response = plan(
        sql="SELECT revenue FROM key_metrics WHERE corp_code = '00000001'",
        calcs=[{"op": "ratio_percent", "a": "revenue", "b": "nope", "name": "r", "label": "r"}],
    )
    answer, _ = ask(box, response)
    assert answer.status == "failed" and answer.failure == "bad_calc"


def test_empty_and_overlong_questions_are_rejected_before_any_llm_call(
    box: sqlite3.Connection,
) -> None:
    llm = FakeLLMClient([])
    for bad in ("", "   ", "가" * 301):
        with pytest.raises(ValueError):
            ask_finance(bad, llm=llm, box=box, as_of=AS_OF)
    assert not llm.calls


# ── 프롬프트 ─────────────────────────────────────────────
class _Recorder(FakeLLMClient):
    def __init__(self, responses: list[str]) -> None:
        super().__init__(responses)
        self.kw: list[dict[str, Any]] = []

    def complete_json(self, system: str, user: str, schema: type, **kw: Any):  # type: ignore[override]
        self.kw.append(kw)
        return super().complete_json(system, user, schema, **kw)


def test_prompt_carries_the_schema_card_date_company_and_effort(box: sqlite3.Connection) -> None:
    llm = _Recorder([VALUE_PLAN])
    ask_finance(
        "가나전자 영업이익",
        llm=llm,
        box=box,
        as_of=AS_OF,
        default_company="가나전자",
        effort="high",
    )
    system, user = llm.calls[0]
    assert "기준일: 2026-12-21" in user and "현재 화면 회사: 가나전자" in user
    assert "질문: 가나전자 영업이익" in user
    assert "00000001 | 가나전자 | GANA ELECTRONICS | 2024, 2025" in user
    assert "00000002 | 다라소프트 | DARA SOFT | 2025" in user
    assert llm.kw[0]["effort"] == "high"
    assert "나눗셈" in system  # SQL 나눗셈 금지 규칙이 프롬프트에 있다


def test_schema_card_documents_exactly_the_allowed_tables_and_columns(
    box: sqlite3.Connection,
) -> None:
    assert {t: tuple(cols) for t, (_, cols) in TABLE_DOCS.items()} == TABLE_COLUMNS
    card = build_schema_card(box)
    for table, columns in TABLE_COLUMNS.items():
        assert table in card and all(c in card for c in columns)


def test_prompt_examples_do_not_reuse_any_dev_or_test_question() -> None:
    """프롬프트 예시가 평가 질문과 겹치면 시험 점수가 부풀 수 있다."""
    prompt = (ROOT / "prompts" / "analysis" / "finance_sql.md").read_text(encoding="utf-8")
    for name in ("finance_qa_dev.jsonl", "finance_qa_test.jsonl"):
        for q in load_questions(ROOT / "data" / "eval" / name):
            assert q.question not in prompt, q.id


# ── 표기 ────────────────────────────────────────────────
def test_format_cell_variants() -> None:
    assert format_cell(None, "amount") == "데이터 없음"
    assert format_cell(333_605_938_000_000, "amount") == "333.61조 원"
    assert format_cell(12.5, "percent") == "12.5%" and format_cell(20.0, "percent") == "20%"
    assert format_cell(2025, "year") == "2025" and format_cell(1234, "count") == "1,234"
    assert format_cell("텍스트", "amount") == "텍스트"  # 숫자가 아닌 값은 그대로


def test_unsupported_numbers_detects_a_number_that_is_not_in_the_table() -> None:
    answer = FinanceAnswer(
        question="q",
        status="answered",
        display_rows=[["2025", "180원"]],
        sentence="2025: 영업이익 999원",
    )
    assert unsupported_numbers(answer) == ["999"]


# ── 채점 ────────────────────────────────────────────────
def _q(**kw: Any) -> Question:
    return Question.model_validate(kw)


def _row(year: int, **amounts: int) -> GoldenRow:
    expected = dict.fromkeys(
        (
            "revenue",
            "operating_income",
            "net_income",
            "net_income_owners",
            "total_liabilities",
            "total_equity",
        ),
        None,
    )
    expected.update(amounts)
    return GoldenRow(
        corp_code=A, corp_name="가나전자", year=year, fs_div="CFS", verified=True, expected=expected
    )


GOLDEN = [
    _row(
        2025,
        revenue=1200,
        operating_income=180,
        net_income=150,
        total_liabilities=450,
        total_equity=900,
    ),
    _row(
        2024,
        revenue=1000,
        operating_income=100,
        net_income=80,
        total_liabilities=400,
        total_equity=800,
    ),
]
Q_VALUE = _q(
    id="x1",
    type="single",
    question="가나전자 2025 영업이익",
    expect={
        "cells": [
            {"kind": "value", "corp": "가나전자", "year": 2025, "metric": "operating_income"}
        ],
        "max_rows": 1,
    },
)


def _answered(rows: list[list], **kw: Any) -> FinanceAnswer:
    return FinanceAnswer(question="q", status="answered", rows=rows, **kw)


def test_scoring_rules_for_answerable_questions() -> None:
    assert score_answer(Q_VALUE, _answered([["가나전자", 2025, 180]]), GOLDEN)[0]
    ok, why = score_answer(Q_VALUE, _answered([["가나전자", 2025, 181]]), GOLDEN)
    assert not ok and "기대 값이 결과에 없음" in why
    ok, why = score_answer(Q_VALUE, _answered([[2024, 100], [2025, 180]]), GOLDEN)
    assert not ok and "행 수" in why  # 표 전체를 쏟아내는 답은 오답
    ok, _ = score_answer(
        Q_VALUE, FinanceAnswer(question="q", status="refused", reason_code="ambiguous"), GOLDEN
    )
    assert not ok  # 답할 수 있는 질문을 거절하면 오답
    ok, _ = score_answer(
        Q_VALUE, FinanceAnswer(question="q", status="failed", failure="sql_error"), GOLDEN
    )
    assert not ok


def test_scoring_rules_for_unanswerable_questions() -> None:
    q = _q(
        id="x2",
        type="unanswerable",
        question="2021 매출",
        expect={"reasons": ["no_such_year", "no_rows"]},
    )
    assert score_answer(
        q, FinanceAnswer(question="q", status="refused", reason_code="no_such_year"), GOLDEN
    )[0]
    assert score_answer(
        q, FinanceAnswer(question="q", status="refused", reason_code="no_rows"), GOLDEN
    )[0]
    ok, why = score_answer(
        q, FinanceAnswer(question="q", status="refused", reason_code="advice_request"), GOLDEN
    )
    assert not ok and "허용 목록" in why
    ok, why = score_answer(q, _answered([[1]]), GOLDEN)
    assert not ok and "거절해야" in why  # 숫자를 내면 실패


# ── suite 실행·정답-DB 일치 점검 ─────────────────────────────
Q_RATIO = _q(
    id="x3",
    type="ratio",
    question="가나전자 2025 영업이익률",
    expect={
        "cells": [
            {"kind": "derived", "name": "operating_margin", "corp": "가나전자", "year": 2025}
        ],
        "max_rows": 1,
    },
)
Q_GROWTH = _q(
    id="x4",
    type="year_compare",
    question="가나전자 매출 증가율",
    expect={
        "cells": [
            {
                "kind": "growth",
                "corp": "가나전자",
                "metric": "revenue",
                "from_year": 2024,
                "to_year": 2025,
            }
        ],
        "max_rows": 1,
    },
)
Q_NO = _q(
    id="x5",
    type="unanswerable",
    question="가나전자 2021 매출",
    expect={"reasons": ["no_such_year"]},
)
# FakeLLMClient는 키가 부분 문자열로 맞으면 응답하므로, 다른 키의 앞부분인 키(영업이익 ⊂ 영업이익률)는
# 더 긴 키 뒤에 둔다.
SUITE_RESPONSES = {
    "질문: 가나전자 2025 영업이익률": plan(
        sql="SELECT year, operating_margin FROM key_metrics WHERE corp_code='00000001' AND year=2025"
    ),
    "질문: 가나전자 2025 영업이익": VALUE_PLAN,
    "질문: 가나전자 매출 증가율": plan(  # 증감률 없이 값만 → 오답이어야 한다
        sql="SELECT year, revenue FROM key_metrics WHERE corp_code='00000001' AND year=2025"
    ),
    "질문: 가나전자 2021 매출": plan(answerable=False, reason_code="no_such_year"),
}


def _suite(box: sqlite3.Connection, split: str, repeat: int = 1):
    llm = FakeLLMClient(SUITE_RESPONSES)
    return run_finance_qa_suite(
        llm,
        box,
        [Q_VALUE, Q_RATIO, Q_GROWTH, Q_NO],
        GOLDEN,
        split=split,
        effort="medium",
        repeat=repeat,
    )


def test_suite_reports_accuracy_by_type_and_the_wrong_answer(box: sqlite3.Connection) -> None:
    result, runs = _suite(box, "dev")
    m = result.metrics
    assert (m["total"], m["correct"], m["accuracy"]) == (4, 3, 0.75)
    assert (m["unanswerable_total"], m["unanswerable_correct"]) == (1, 1)
    assert m["sql_error_rate"] == 0 and m["hallucinated_numbers"] == 0
    assert "accuracy_target_met" not in m  # 사전 목표 판정은 시험용에서만
    assert [f["id"] for f in result.failures] == ["x4"]
    assert result.breakdown["year_compare"]["accuracy"] == 0.0
    assert result.config["effort"] == "medium" and result.config["as_of"] == "2026-12-21"
    assert len(runs) == 1


def test_suite_judges_targets_only_on_the_test_split_and_by_the_first_run(
    box: sqlite3.Connection,
) -> None:
    result, runs = _suite(box, "test", repeat=2)
    m = result.metrics
    assert m["accuracy_target_met"] is False  # 3/4 = 0.75 < 0.85
    assert m["unanswerable_target_met"] is True and m["sql_error_target_met"] is True
    assert m["hallucination_target_met"] is True
    assert m["consistency"] == 1.0 and len(runs) == 2


def test_golden_matches_the_sandbox_and_a_mismatch_is_reported(box: sqlite3.Connection) -> None:
    assert check_golden_against_sandbox([Q_VALUE, Q_RATIO, Q_GROWTH], GOLDEN, box) == []
    bad = [_row(2025, revenue=1200, operating_income=999, total_liabilities=450, total_equity=900)]
    problems = check_golden_against_sandbox([Q_VALUE], bad, box)
    assert problems and "x1" in problems[0] and "999" in problems[0]


def test_sql_plan_requires_a_consistent_shape() -> None:
    with pytest.raises(ValueError):
        SqlPlan(answerable=True)  # sql 없음
    with pytest.raises(ValueError):
        SqlPlan(answerable=False)  # 사유 없음
    assert SqlPlan(answerable=False, reason_code="ambiguous").sql is None
