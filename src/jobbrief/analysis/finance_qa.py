"""재무 자연어 질의: 질문 → (LLM) SQL 계획 → 검증·실행(샌드박스) → 코드가 표·문장 생성.

- LLM은 질문마다 1회 호출하고 SQL과 열 표시 정보만 낸다. 숫자가 든 문장은 쓰지 않는다.
- SQL은 `db/safe_sql.py`가 검증한다. 거부·오류가 나도 LLM에 고쳐 쓰게 하지 않는다(한 번에 맞힌다).
- 비율·증감률은 SQL이 아니라 `calcs`로 받아 코드의 `ratio_percent`·`growth_percent`로 계산한다.
- 화면의 모든 숫자는 DB 결과(또는 위 두 함수의 결과)에서 온다.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import date

from jobbrief.analysis.company import growth_percent
from jobbrief.analysis.finance_render import (
    FAILURE_MESSAGES,
    KNOWN_LABELS,
    SOURCE_NOTE,
    build_sentence,
    column_kind,
    format_cell,
    refusal,
    safe_label,
)
from jobbrief.db.metrics import ratio_percent
from jobbrief.db.safe_sql import QueryResult, SafeSqlError, execute, validate_sql
from jobbrief.db.sandbox import TABLE_COLUMNS
from jobbrief.llm.client import LLMClient, LLMOutputError
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.finance_qa import AnswerColumn, CalcSpec, FinanceAnswer, SqlPlan

logger = logging.getLogger(__name__)

MAX_QUESTION_CHARS = 300
DEFAULT_EFFORT = "medium"
_SQL_FAILURE_KIND = {"rejected": "sql_rejected", "timeout": "sql_timeout", "error": "sql_error"}

# 프롬프트의 표·열 설명. 열 목록은 `TABLE_COLUMNS`와 같아야 한다(테스트로 확인).
TABLE_DOCS: dict[str, tuple[str, dict[str, str]]] = {
    "companies": (
        "재무 데이터가 있는 회사 목록",
        {
            "corp_code": "고유번호(다른 표와 연결하는 키)",
            "corp_name": "회사 이름",
            "corp_name_eng": "영문 이름",
        },
    ),
    "key_metrics": (
        "회사·사업연도별 핵심 지표. 1행 = 회사 1곳 × 1개 연도. 금액은 원 단위 정수, 비율은 %",
        {
            "corp_code": "고유번호",
            "year": "사업연도",
            "fs_div": "CFS 연결 / OFS 별도(연결이 있으면 연결)",
            "revenue": "매출(금융업은 NULL일 수 있음)",
            "operating_income": "영업이익",
            "net_income": "당기순이익",
            "net_income_owners": "지배기업 소유주 귀속 당기순이익(지배주주 순이익)",
            "total_assets": "자산총계",
            "total_liabilities": "부채총계",
            "total_equity": "자본총계",
            "net_interest_income": "순이자이익(금융업만)",
            "operating_margin": "영업이익률 %(코드가 계산해 둔 값)",
            "debt_ratio": "부채비율 %(코드가 계산해 둔 값)",
            "revenue_is_proxy": "1이면 매출 대신 대체 계정을 썼음",
            "revenue_label": "매출로 쓴 계정 이름 또는 '매출 계정 없음' 안내",
        },
    ),
    "financial_statements": (
        "재무제표 계정 원자료(key_metrics에 없는 계정을 찾을 때만 사용). 금액은 원 단위",
        {
            "corp_code": "고유번호",
            "year": "사업연도",
            "fs_div": "CFS 연결 / OFS 별도",
            "sj_div": "BS 재무상태, IS 손익, CIS 포괄손익, CF 현금흐름, SCE 자본변동",
            "account_id": "표준 계정 코드",
            "account_nm": "계정 이름(회사마다 표기가 다르다)",
            "amount": "당기 금액",
        },
    ),
}


def build_schema_card(box: sqlite3.Connection) -> str:
    """프롬프트에 넣는 표·열 설명과 회사 목록(적재된 연도 포함)을 만든다."""
    lines = ["## 사용할 수 있는 표 (이 밖의 표·열은 없습니다)"]
    for table, (summary, columns) in TABLE_DOCS.items():
        lines.append(f"- {table}: {summary}")
        lines.extend(f"    - {name}: {doc}" for name, doc in columns.items())
    lines.append("\n## 회사 목록 (corp_code | 이름 | 영문 이름 | 적재된 사업연도)")
    for code, name, eng, years in box.execute(
        """
        SELECT c.corp_code, c.corp_name, c.corp_name_eng,
               (SELECT group_concat(year, ', ') FROM
                  (SELECT DISTINCT year FROM key_metrics k WHERE k.corp_code = c.corp_code
                   ORDER BY year)) AS years
        FROM companies c ORDER BY c.corp_code
        """
    ):
        lines.append(f"- {code} | {name} | {eng or '-'} | {years or '없음'}")
    return "\n".join(lines)


def _failed(
    question: str, kind: str, *, sql: str | None, attempted: bool, message: str | None = None
) -> FinanceAnswer:
    return FinanceAnswer(
        question=question,
        status="failed",
        failure=kind,  # type: ignore[arg-type]
        message=message or FAILURE_MESSAGES[kind],
        attempted_sql=attempted,
        sql=sql,
    )


def _apply_calcs(
    names: list[str], rows: list[list], calcs: list[CalcSpec]
) -> tuple[list[str], list[list]] | None:
    """calc마다 같은 행의 두 열로 값을 계산해 열을 덧붙인다. 열이 없거나 숫자가 아니면 None."""
    index = {n.lower(): i for i, n in enumerate(names)}
    out_names = list(names)
    out_rows = [list(r) for r in rows]
    for calc in calcs:
        a, b = index.get(calc.a.lower()), index.get(calc.b.lower())
        if a is None or b is None or calc.name.lower() in {n.lower() for n in out_names}:
            return None
        func = growth_percent if calc.op == "growth_percent" else ratio_percent
        for row in out_rows:
            x, y = row[a], row[b]
            if any(v is not None and (isinstance(v, (str, bool)) or v != v) for v in (x, y)):
                return None  # 숫자가 아님
            row.append(func(x, y))  # type: ignore[arg-type]
        out_names.append(calc.name)
    return out_names, out_rows


def _render(question: str, plan: SqlPlan, validated_sql: str, result: QueryResult) -> FinanceAnswer:
    """실행 결과와 계획의 표시 정보로 응답을 만든다(숫자는 모두 결과에서)."""
    base = dict(question=question, attempted_sql=True, sql=validated_sql)
    if not result.rows:
        return refusal(question, "no_rows").model_copy(update=base)
    calced = _apply_calcs(result.columns, [list(r) for r in result.rows], plan.calcs)
    if calced is None:
        return _failed(question, "bad_calc", sql=validated_sql, attempted=True)
    names, rows = calced
    specs = {s.name.lower(): s for s in plan.columns}
    calc_names = {c.name.lower() for c in plan.calcs}
    columns: list[AnswerColumn] = []
    for i, name in enumerate(names):
        spec = specs.get(name.lower())
        if name.lower() in calc_names:
            calc = next(c for c in plan.calcs if c.name.lower() == name.lower())
            columns.append(
                AnswerColumn(name=name, label=safe_label(calc.label, name), kind="percent")
            )
            continue
        sample = next((r[i] for r in rows if r[i] is not None), None)
        kind = column_kind(name, spec.kind if spec else None, sample)
        label = safe_label(spec.label if spec else None, KNOWN_LABELS.get(name.lower(), name))
        columns.append(AnswerColumn(name=name, label=label, kind=kind))
    display = [[format_cell(v, c.kind) for v, c in zip(r, columns, strict=True)] for r in rows]
    answer = FinanceAnswer(
        **base,  # type: ignore[arg-type]
        status="answered",
        columns=columns,
        rows=rows,
        display_rows=display,
        truncated=result.truncated,
        source_note=SOURCE_NOTE,
    )
    return answer.model_copy(update={"sentence": build_sentence(answer)})


def ask_finance(
    question: str,
    *,
    llm: LLMClient,
    box: sqlite3.Connection,
    as_of: date,
    default_company: str | None = None,
    effort: str = DEFAULT_EFFORT,
) -> FinanceAnswer:
    """재무 질문 하나에 답한다. `box`는 `build_sandbox()`로 만든 메모리 DB다.

    답할 수 없거나 실패해도 예외를 내지 않고 상태(`refused`/`failed`)로 돌려준다.
    질문이 비었거나 `MAX_QUESTION_CHARS`를 넘으면 ValueError(화면에서 먼저 막는다).
    """
    text = question.strip()
    if not text or len(text) > MAX_QUESTION_CHARS:
        raise ValueError(f"질문은 1~{MAX_QUESTION_CHARS}자여야 합니다")
    prompt = load_prompt(
        "analysis/finance_sql.md",
        as_of=as_of.isoformat(),
        default_company=default_company or "없음",
        schema_card=build_schema_card(box),
        question=text,
    )
    try:
        plan = llm.complete_json(
            prompt.system, prompt.user, SqlPlan, effort=effort, label="finance_qa"
        )
    except LLMOutputError as exc:
        logger.warning("재무 질의 계획 형식 오류: %s", exc)
        return _failed(text, "llm_output", sql=None, attempted=False)
    if not plan.answerable:
        return refusal(text, plan.reason_code)  # type: ignore[arg-type]
    try:
        validated = validate_sql(plan.sql or "")
        result = execute(box, validated)
    except SafeSqlError as exc:
        logger.info("재무 질의 SQL 실패(%s): %s", exc.kind, exc.message)
        return _failed(text, _SQL_FAILURE_KIND[exc.kind], sql=plan.sql, attempted=True)
    return _render(text, plan, validated.sql, result)


__all__ = ["TABLE_COLUMNS", "TABLE_DOCS", "ask_finance", "build_schema_card"]
