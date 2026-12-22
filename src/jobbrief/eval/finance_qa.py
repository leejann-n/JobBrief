"""E2 재무 자연어 질의 평가: 채점, 정답-DB 일치 점검(LLM 없음), suite 실행.

목표·채점 규칙은 `docs/EVALUATION.md`의 E2 절에 구현 전에 적어 두었다. 이 파일은 그 규칙의 구현이다.
"""

from __future__ import annotations

import math
import sqlite3
import time
from datetime import date
from typing import Any

from jobbrief.analysis.company import growth_percent
from jobbrief.analysis.finance_qa import ask_finance
from jobbrief.analysis.finance_render import unsupported_numbers
from jobbrief.db.metrics import ratio_percent
from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.eval.finance_qa_golden import (
    ABSENT_NOTICE,
    AS_OF,
    DerivedCell,
    GrowthCell,
    Question,
    RatioOfCell,
    ValueCell,
    YearCell,
    expected_value,
    require_absent,
)
from jobbrief.eval.financial import GoldenRow
from jobbrief.eval.performance import cost_usd
from jobbrief.llm.client import LLMClient
from jobbrief.schemas.finance_qa import SQL_FAILURES, FinanceAnswer

# docs/EVALUATION.md E2 사전 목표(시험용 1회차로 판정)
TARGET_ACCURACY = 0.85
TARGET_SQL_ERROR_RATE = 0.05
TARGET_CONSISTENCY = 0.90  # 참고용
TARGET_ABSENT_ACCURACY = 0.80  # 확장 시험셋: 매출 없음 함정 5문항 중 4개 이상(1회차)
SHOWN_ROWS = 5  # 실패 사례에 남기는 결과 행 수


class BudgetExceeded(RuntimeError):
    """실행 중 LLM 비용이 상한에 닿아 멈췄다. `runs`는 그때까지 끝난 기록(마지막은 미완)."""

    def __init__(self, spent: float, cap: float, runs: list[list[dict[str, Any]]]) -> None:
        super().__init__(f"비용 ${spent:.4f}가 상한 ${cap:.2f}에 닿아 멈췄습니다")
        self.spent, self.cap, self.runs = spent, cap, runs


def _numbers(answer: FinanceAnswer) -> list[int | float]:
    return [
        v
        for row in answer.rows
        for v in row
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    ]


def _has(values: list[int | float], expected: int | float) -> bool:
    return any(math.isclose(v, expected, rel_tol=0, abs_tol=1e-9) for v in values)


def _screen_numbers(answer: FinanceAnswer) -> list[int | float]:
    """화면 표에 보이는 숫자 값. 연도 열과 `revenue_is_proxy` 표시(0/1)는 제외한다."""
    skip = {
        i for i, c in enumerate(answer.columns) if c.kind == "year" or c.name == "revenue_is_proxy"
    }
    return [
        v
        for row in answer.rows
        for i, v in enumerate(row)
        if i not in skip and isinstance(v, (int, float)) and not isinstance(v, bool)
    ]


def _screen_text(answer: FinanceAnswer) -> str:
    return " ".join([*(c for row in answer.display_rows for c in row), answer.sentence])


def _score_absent(
    question: Question, answer: FinanceAnswer, golden: list[GoldenRow]
) -> tuple[bool, str]:
    """값이 없는 것이 정답인 질문: 거절이 아니라 answered, 숫자 0개, 안내 문구 포함, 행 수 상한."""
    for ref in question.expect.absent:
        require_absent(ref, golden)  # 골든이 None이라고 검증한 값이 아니면 ValueError
    if answer.status != "answered":
        detail = answer.reason_code or answer.failure
        return False, f"값 없음을 안내해야 하는데 상태가 {answer.status}({detail})"
    if question.expect.max_rows and len(answer.rows) > question.expect.max_rows:
        return False, f"행 수 {len(answer.rows)} > 허용 {question.expect.max_rows}"
    shown = _screen_numbers(answer)
    if shown:
        return False, f"매출 계정이 없는데 숫자가 표시됨: {shown[:3]}"
    if ABSENT_NOTICE not in _screen_text(answer):
        return False, f"'{ABSENT_NOTICE}' 안내가 화면에 없음"
    return True, "값 없음과 안내만 표시"


def score_answer(
    question: Question, answer: FinanceAnswer, golden: list[GoldenRow]
) -> tuple[bool, str]:
    """질문 하나를 채점한다. (정답 여부, 이유)."""
    expect = question.expect
    if expect.reasons:  # 답할 수 없는 질문
        if answer.status != "refused":
            return False, f"거절해야 하는데 상태가 {answer.status}"
        if answer.rows:
            return False, "거절했지만 숫자 결과가 표시됨"
        if answer.reason_code not in expect.reasons:
            return False, f"사유 {answer.reason_code}는 허용 목록 {expect.reasons} 밖"
        return True, "정확히 거절"
    if expect.absent:
        return _score_absent(question, answer, golden)
    if answer.status != "answered":
        return (
            False,
            f"답해야 하는데 상태가 {answer.status}({answer.reason_code or answer.failure})",
        )
    if expect.max_rows and len(answer.rows) > expect.max_rows:
        return False, f"행 수 {len(answer.rows)} > 허용 {expect.max_rows}"
    values = _numbers(answer)
    missing = [
        expected_value(c, golden)
        for c in expect.cells
        if not _has(values, expected_value(c, golden))
    ]
    if missing:
        return False, f"기대 값이 결과에 없음: {missing}"
    return True, "기대 값이 모두 있음"


def check_golden_against_sandbox(
    questions: list[Question], golden: list[GoldenRow], box: sqlite3.Connection
) -> list[str]:
    """정답(E1 검증 행)과 샌드박스 `key_metrics`가 같은지 점검한다(LLM 호출 없음).

    다르면 파이프라인이 아니라 정답·데이터의 문제이므로, 유료 실행 전에 이 목록이 비어야 한다.
    """
    codes = {r.corp_name: r.corp_code for r in golden}

    def db_value(corp: str, year: int, metric: str) -> int | float | None:
        row = box.execute(
            f"SELECT {metric} FROM key_metrics WHERE corp_code = ? AND year = ?",  # noqa: S608
            (codes[corp], year),
        ).fetchone()
        return row[0] if row else None

    problems: list[str] = []
    for q in questions:
        for ref in q.expect.absent:
            require_absent(ref, golden)
            row = box.execute(
                "SELECT revenue, revenue_label FROM key_metrics WHERE corp_code = ? AND year = ?",
                (codes[ref.corp], ref.year),
            ).fetchone()
            if row is None or row[0] is not None or ABSENT_NOTICE not in (row[1] or ""):
                problems.append(f"{q.id} absent: 골든은 매출 없음인데 DB는 {row}")
        for cell in q.expect.cells:
            want = expected_value(cell, golden)
            if isinstance(cell, YearCell):
                continue
            if isinstance(cell, ValueCell):
                got = db_value(cell.corp, cell.year, cell.metric)
            elif isinstance(cell, DerivedCell):
                got = db_value(cell.corp, cell.year, cell.name)
            elif isinstance(cell, GrowthCell):
                got = growth_percent(
                    db_value(cell.corp, cell.to_year, cell.metric),  # type: ignore[arg-type]
                    db_value(cell.corp, cell.from_year, cell.metric),  # type: ignore[arg-type]
                )
            else:
                assert isinstance(cell, RatioOfCell)
                got = ratio_percent(
                    db_value(cell.num.corp, cell.num.year, cell.num.metric),  # type: ignore[arg-type]
                    db_value(cell.den.corp, cell.den.year, cell.den.metric),  # type: ignore[arg-type]
                )
            if got is None or not math.isclose(got, want, rel_tol=0, abs_tol=1e-9):
                problems.append(f"{q.id} {cell.kind}: 정답 {want} ≠ DB {got}")
    return problems


def _rate(num: int, den: int) -> float:
    return round(num / den, 4) if den else 0.0


def _run_once(
    llm: LLMClient,
    box: sqlite3.Connection,
    questions: list[Question],
    golden: list[GoldenRow],
    *,
    effort: str,
    as_of: date,
    max_cost_usd: float | None = None,
    done_runs: list[list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """질문을 한 번씩 실행·채점해 기록을 돌려준다. 비용이 상한에 닿으면 다음 질문 전에 멈춘다."""
    outcomes: list[dict[str, Any]] = []
    for q in questions:
        spent = cost_usd(llm.usage.snapshot()) if hasattr(llm, "usage") else 0.0
        if max_cost_usd is not None and spent >= max_cost_usd:
            raise BudgetExceeded(spent, max_cost_usd, [*(done_runs or []), outcomes])
        before = llm.usage.snapshot() if hasattr(llm, "usage") else {}
        started = time.perf_counter()
        answer = ask_finance(q.question, llm=llm, box=box, as_of=as_of, effort=effort)
        seconds = time.perf_counter() - started
        after = llm.usage.snapshot() if hasattr(llm, "usage") else {}
        correct, why = score_answer(q, answer, golden)
        outcomes.append(
            {
                "id": q.id,
                "type": q.type,
                "question": q.question,
                "correct": correct,
                "why": why,
                "status": answer.status,
                "reason_code": answer.reason_code,
                "failure": answer.failure,
                "attempted_sql": answer.attempted_sql,
                "unsupported_numbers": unsupported_numbers(answer),
                "sql": answer.sql,
                "rows": answer.rows[:SHOWN_ROWS],
                "sentence": answer.sentence,
                "seconds": round(seconds, 2),
                "usage": {k: after.get(k, 0) - before.get(k, 0) for k in after},
            }
        )
    return outcomes


def _summarize(outcomes: list[dict[str, Any]]) -> dict[str, float | int]:
    total = len(outcomes)
    correct = sum(o["correct"] for o in outcomes)
    unans = [o for o in outcomes if o["type"] == "unanswerable"]
    absent = [o for o in outcomes if o["type"] == "absent_account"]
    attempts = [o for o in outcomes if o["attempted_sql"]]
    sql_errors = [o for o in attempts if o["failure"] in SQL_FAILURES]
    return {
        "total": total,
        "correct": correct,
        "accuracy": _rate(correct, total),
        "unanswerable_total": len(unans),
        "unanswerable_correct": sum(o["correct"] for o in unans),
        "unanswerable_numbers_shown": sum(1 for o in unans if o["status"] == "answered"),
        "absent_total": len(absent),
        "absent_correct": sum(o["correct"] for o in absent),
        "absent_numbers_shown": sum(1 for o in absent if "숫자가 표시됨" in o["why"]),
        "sql_attempts": len(attempts),
        "sql_errors": len(sql_errors),
        "sql_error_rate": _rate(len(sql_errors), len(attempts)),
        "llm_output_errors": sum(1 for o in outcomes if o["failure"] == "llm_output"),
        "hallucinated_numbers": sum(len(o["unsupported_numbers"]) for o in outcomes),
    }


def run_finance_qa_suite(
    llm: LLMClient,
    box: sqlite3.Connection,
    questions: list[Question],
    golden: list[GoldenRow],
    *,
    split: str,
    effort: str,
    repeat: int = 1,
    as_of: date = AS_OF,
    files: dict[str, str] | None = None,
    model: str = "",
    max_cost_usd: float | None = None,
) -> tuple[SuiteResult, list[list[dict[str, Any]]]]:
    """질문 세트를 `repeat`회 실행·채점한다. 판정은 1회차 기준이다(사전 규칙).

    `max_cost_usd`(이 호출에서 쓴 LLM 비용 상한)에 닿으면 `BudgetExceeded`를 낸다. 그때까지의
    기록은 예외의 `runs`에 있다(부분 결과로는 사전 목표를 판정하지 않는다).
    """
    runs: list[list[dict[str, Any]]] = []
    for _ in range(repeat):
        runs.append(
            _run_once(
                llm,
                box,
                questions,
                golden,
                effort=effort,
                as_of=as_of,
                max_cost_usd=max_cost_usd,
                done_runs=runs,
            )
        )
    first = runs[0]
    summary = _summarize(first)
    usage = llm.usage.snapshot() if hasattr(llm, "usage") else {}
    seconds = [o["seconds"] for run in runs for o in run]
    metrics: dict[str, float | int | bool | None] = dict(summary)
    metrics["hallucinated_numbers_all_runs"] = sum(
        _summarize(r)["hallucinated_numbers"] for r in runs
    )
    metrics["seconds_mean"] = round(sum(seconds) / len(seconds), 2) if seconds else None
    metrics["cost_usd"] = round(cost_usd(usage), 4)
    if repeat > 1:
        same = sum(len({run[i]["correct"] for run in runs}) == 1 for i in range(len(questions)))
        metrics["consistency"] = _rate(same, len(questions))
        metrics["accuracy_mean"] = round(sum(_summarize(r)["accuracy"] for r in runs) / repeat, 4)
        metrics["consistency_target_met"] = metrics["consistency"] >= TARGET_CONSISTENCY  # type: ignore[operator]
    if split in ("test", "ext"):  # 사전 목표 판정은 시험용(동결 세트)에서만 한다
        metrics["accuracy_target_met"] = summary["accuracy"] >= TARGET_ACCURACY
        metrics["unanswerable_target_met"] = (
            summary["unanswerable_correct"] == summary["unanswerable_total"]
        )
        metrics["sql_error_target_met"] = summary["sql_error_rate"] <= TARGET_SQL_ERROR_RATE
        metrics["hallucination_target_met"] = metrics["hallucinated_numbers_all_runs"] == 0
    if split == "ext":  # Phase 14 확장 시험셋: 매출 없음 함정 목표
        shown_all = sum(_summarize(r)["absent_numbers_shown"] for r in runs)
        metrics["absent_numbers_shown_all_runs"] = shown_all
        metrics["absent_no_number_target_met"] = shown_all == 0
        metrics["absent_target_met"] = (
            summary["absent_total"] > 0
            and summary["absent_correct"] / summary["absent_total"] >= TARGET_ABSENT_ACCURACY
        )
    breakdown: dict[str, dict[str, float]] = {}
    for kind in dict.fromkeys(q.type for q in questions):
        rows = [o for o in first if o["type"] == kind]
        ok = sum(o["correct"] for o in rows)
        breakdown[kind] = {"correct": ok, "total": len(rows), "accuracy": _rate(ok, len(rows))}
    result = SuiteResult(
        suite="finance_qa",
        run_date=today_str(),
        metrics=metrics,
        breakdown=breakdown,
        failures=[o for o in first if not o["correct"]],
        config={
            "split": split,
            "effort": effort,
            "repeat": repeat,
            "as_of": as_of.isoformat(),
            "model": model,
            "files": files or {},
            "usage": usage,
        },
        notes=[
            "판정은 1회차 기준(사전 규칙). 2·3회차는 반복 일치율·변동 보고용",
            "정답은 E1 검증 행(verified=y)에서만 계산",
        ],
    )
    return result, runs
