"""LLM이 만든 SQL을 실행 전에 검증하고, 샌드박스에서 제한을 걸어 실행한다.

겹겹이 막는다(어느 한 층이 뚫려도 다음 층이 막는다).
1. 파싱(sqlglot): 한 문장짜리 `SELECT`만, 주석 없음, **허용한 구문 노드만**(나눗셈 등은 거부)
2. 허용 목록: 표·열·함수. 스키마 한정자(`main.x`)·표 함수·`UNION`·`WITH`·윈도 함수 거부
3. 실행 직전: 바깥 `LIMIT`을 코드가 정한다(사용자 LIMIT은 상한으로만 인정). 검증한 AST를 다시 SQL로
   만들어 실행한다(검증한 것과 실행하는 것이 같다)
4. 엔진 수준: SQLite 인가 콜백(허용 표·열·함수의 읽기만 승인), `query_only`, 시간 상한(진행 핸들러)
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from jobbrief.db.sandbox import TABLE_COLUMNS

MAX_SQL_CHARS = 2000
MAX_ROWS = 50
DEFAULT_TIMEOUT_S = 2.0
MAX_JOINS = 2
MAX_SELECTS = 4  # 바깥 쿼리 + 하위 쿼리 3개까지
_PROGRESS_STEPS = 1000  # SQLite VM 명령 이만큼마다 시간을 확인한다

ALLOWED_FUNCTIONS = frozenset(
    {"sum", "avg", "min", "max", "count", "round", "abs", "coalesce", "ifnull", "nullif", "like"}
)
# 허용하는 구문 노드. 여기에 없는 노드는 모두 거부한다(화이트리스트).
_ALLOWED_NODES: tuple[type[exp.Expression], ...] = (
    exp.Select, exp.From, exp.Table, exp.TableAlias, exp.Alias, exp.Identifier, exp.Column,
    exp.Star, exp.Literal, exp.Null, exp.Boolean, exp.Where, exp.Group, exp.Having, exp.Order,
    exp.Ordered, exp.Limit, exp.Join, exp.Subquery, exp.Paren, exp.Distinct, exp.And, exp.Or,
    exp.Not, exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Like, exp.In, exp.Between,
    exp.Is, exp.Add, exp.Sub, exp.Mul, exp.Neg, exp.Tuple, exp.Case, exp.If, exp.Sum, exp.Avg,
    exp.Min, exp.Max, exp.Count, exp.Round, exp.Abs, exp.Coalesce, exp.Nullif,
)  # fmt: skip
_REASONS: dict[type[exp.Expression], str] = {
    exp.Div: "SQL에서 나눗셈은 금지입니다(비율·증감률은 코드가 계산합니다)",
    exp.Union: "UNION은 허용하지 않습니다",
    exp.With: "WITH(CTE)는 허용하지 않습니다",
    exp.Window: "윈도 함수는 허용하지 않습니다",
    exp.Anonymous: "허용 목록에 없는 함수입니다",
    exp.Offset: "OFFSET은 허용하지 않습니다",
}


class SafeSqlError(Exception):
    """검증 거부(`rejected`)·시간 초과(`timeout`)·실행 오류(`error`). 평가에서는 모두 SQL 오류."""

    def __init__(self, kind: Literal["rejected", "timeout", "error"], message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


@dataclass(frozen=True)
class ValidatedSql:
    """검증을 통과해 실행해도 되는 SQL(바깥 LIMIT까지 정한 최종 문장)."""

    sql: str
    row_limit: int  # 호출자에게 돌려줄 최대 행 수(실행은 row_limit+1행까지 읽어 잘림을 안다)


@dataclass(frozen=True)
class QueryResult:
    """실행 결과. `truncated`는 상한 때문에 행이 잘렸다는 뜻이다."""

    columns: list[str]
    rows: list[tuple]
    truncated: bool


def _reject(message: str) -> SafeSqlError:
    return SafeSqlError("rejected", message)


def _parse_single_select(sql: str) -> exp.Select:
    """한 문장짜리 SELECT만 AST로 돌려준다."""
    if not isinstance(sql, str) or not sql.strip():
        raise _reject("SQL이 비어 있습니다")
    if len(sql) > MAX_SQL_CHARS:
        raise _reject(f"SQL이 너무 깁니다({MAX_SQL_CHARS}자 초과)")
    if "\x00" in sql:
        raise _reject("허용되지 않는 문자가 있습니다")
    if "--" in sql or "/*" in sql:
        raise _reject("주석은 허용하지 않습니다")
    try:
        statements = [s for s in sqlglot.parse(sql, read="sqlite") if s is not None]
    except SqlglotError as exc:
        raise _reject(f"SQL을 해석하지 못했습니다: {str(exc)[:80]}") from exc
    if len(statements) != 1:
        raise _reject("SQL은 한 문장이어야 합니다")
    root = statements[0]
    if not isinstance(root, exp.Select):
        raise _reject(f"SELECT만 허용합니다({type(root).__name__} 거부)")
    return root


def _check_nodes(root: exp.Select) -> None:
    """허용한 구문 노드와 함수만 쓰였는지, 규모 제한을 지켰는지 본다."""
    for node in root.walk():
        if isinstance(node, _ALLOWED_NODES):
            continue
        for kind, reason in _REASONS.items():
            if isinstance(node, kind):
                raise _reject(reason)
        raise _reject(f"허용되지 않는 구문입니다({type(node).__name__})")
    if len(list(root.find_all(exp.Join))) > MAX_JOINS:
        raise _reject(f"JOIN은 {MAX_JOINS}개까지만 허용합니다")
    if len(list(root.find_all(exp.Select))) > MAX_SELECTS:
        raise _reject("하위 쿼리가 너무 깊습니다")


def _check_tables_and_columns(root: exp.Select) -> None:
    """허용 표·열만 쓰였는지 본다(한정자 `main.x` 거부, 표 함수 거부)."""
    qualifiers: set[str] = set()
    columns: set[str] = set()
    tables = list(root.find_all(exp.Table))
    if not tables:
        raise _reject("조회할 표가 없습니다")
    for table in tables:
        if table.args.get("db") or table.args.get("catalog"):
            raise _reject("스키마 한정자(main.x 등)는 허용하지 않습니다")
        if not isinstance(table.this, exp.Identifier):
            raise _reject("표 함수는 허용하지 않습니다")
        name = table.name.lower()
        if name not in TABLE_COLUMNS:
            raise _reject(f"허용되지 않는 표입니다: {table.name}")
        qualifiers.update({name, table.alias_or_name.lower()})
        columns.update(TABLE_COLUMNS[name])
    for sub in root.find_all(exp.Subquery):
        if sub.alias:
            qualifiers.add(sub.alias.lower())
    columns.update(a.alias.lower() for a in root.find_all(exp.Alias) if a.alias)
    for col in root.find_all(exp.Column):
        if col.table and col.table.lower() not in qualifiers:
            raise _reject(f"알 수 없는 표 별칭입니다: {col.table}")
        if col.name.lower() not in columns:
            raise _reject(f"허용되지 않는 열입니다: {col.name}")


def _check_functions(root: exp.Select) -> None:
    """허용 목록의 함수만 쓰였는지 본다(`CASE`/`IF`는 구문으로 허용)."""
    for func in root.find_all(exp.Func):
        if isinstance(func, (exp.Case, exp.If)):
            continue
        if not isinstance(func, _ALLOWED_NODES):
            raise _reject(f"허용되지 않는 함수입니다: {func.sql_name()}")


def _apply_limit(root: exp.Select) -> int:
    """바깥 LIMIT을 정한다. 사용자 LIMIT은 `MAX_ROWS` 이하일 때만 그 값으로 인정한다."""
    limit = root.args.get("limit")
    wanted = MAX_ROWS
    probe = 1  # 상한 때문에 잘렸는지 알려고 한 행 더 읽는다
    if limit is not None:
        value = limit.expression
        if not (isinstance(value, exp.Literal) and not value.is_string and value.name.isdigit()):
            raise _reject("LIMIT은 정수여야 합니다")
        asked = int(value.name)
        wanted = max(1, min(asked, MAX_ROWS))
        if asked <= MAX_ROWS:
            probe = 0  # 사용자가 정한 개수는 잘린 것이 아니다
    root.set("limit", exp.Limit(expression=exp.Literal.number(wanted + probe)))
    return wanted


def validate_sql(sql: str) -> ValidatedSql:
    """SQL을 검증하고 실행할 최종 문장을 돌려준다. 하나라도 어기면 `SafeSqlError("rejected")`."""
    root = _parse_single_select(sql)
    _check_nodes(root)
    _check_tables_and_columns(root)
    _check_functions(root)
    row_limit = _apply_limit(root)
    return ValidatedSql(sql=root.sql(dialect="sqlite"), row_limit=row_limit)


def _authorizer(action: int, arg1: str | None, arg2: str | None, dbname: str | None, _src):  # noqa: ANN001, ANN202
    """SQLite 엔진 수준 인가: 허용 표·열의 읽기와 허용 함수만 승인한다."""
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ:
        columns = TABLE_COLUMNS.get((arg1 or "").lower())
        ok = columns is not None and dbname in (None, "main") and (
            not arg2 or arg2.lower() in columns
        )  # fmt: skip
        return sqlite3.SQLITE_OK if ok else sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION:
        return (
            sqlite3.SQLITE_OK if (arg2 or "").lower() in ALLOWED_FUNCTIONS else sqlite3.SQLITE_DENY
        )
    return sqlite3.SQLITE_DENY


def execute(
    conn: sqlite3.Connection, validated: ValidatedSql, *, timeout_s: float = DEFAULT_TIMEOUT_S
) -> QueryResult:
    """검증된 SQL을 실행한다. 시간 상한과 인가 콜백을 걸고, 끝나면 풀어 둔다."""
    deadline = time.monotonic() + timeout_s
    timed_out = False

    def _progress() -> int:
        nonlocal timed_out
        if time.monotonic() > deadline:
            timed_out = True
            return 1  # 0이 아니면 실행을 중단한다
        return 0

    conn.set_authorizer(_authorizer)
    conn.set_progress_handler(_progress, _PROGRESS_STEPS)
    try:
        cursor = conn.execute(validated.sql)
        columns = [d[0] for d in cursor.description or []]
        fetched = cursor.fetchmany(validated.row_limit + 1)
    except sqlite3.Error as exc:
        if timed_out:
            raise SafeSqlError("timeout", f"실행 시간이 {timeout_s:g}초를 넘었습니다") from exc
        raise SafeSqlError("error", f"실행 오류: {str(exc)[:100]}") from exc
    finally:
        conn.set_progress_handler(None, 0)
        conn.set_authorizer(None)
    return QueryResult(
        columns=columns,
        rows=[tuple(r) for r in fetched[: validated.row_limit]],
        truncated=len(fetched) > validated.row_limit,
    )


def run_safe_select(
    conn: sqlite3.Connection, sql: str, *, timeout_s: float = DEFAULT_TIMEOUT_S
) -> QueryResult:
    """검증 후 실행. 검증 거부·시간 초과·실행 오류는 모두 `SafeSqlError`다."""
    return execute(conn, validate_sql(sql), timeout_s=timeout_s)
