"""SQL 안전장치: 정상 질의는 통과하고, 공격성 SQL은 어떤 경로로도 데이터를 내놓지 못한다."""

# ruff: noqa: E501  (SQL 문자열이 데이터라 한 줄이 길다)

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from jobbrief.db.connection import connect
from jobbrief.db.metrics import get_key_metrics
from jobbrief.db.safe_sql import (
    MAX_ROWS,
    SafeSqlError,
    ValidatedSql,
    execute,
    run_safe_select,
    validate_sql,
)
from jobbrief.db.sandbox import TABLE_COLUMNS, build_sandbox, display_name

A, B = "00000001", "00000002"


def _add_year(
    conn: sqlite3.Connection, corp: str, year: int, rev: int, op: int, ni: int, liab: int, eq: int
) -> None:
    rows = [
        ("IS", "ifrs-full_Revenue", "매출액", rev),
        ("IS", "dart_OperatingIncomeLoss", "영업이익", op),
        ("IS", "ifrs-full_ProfitLoss", "당기순이익", ni),
        ("BS", "ifrs-full_Liabilities", "부채총계", liab),
        ("BS", "ifrs-full_Equity", "자본총계", eq),
    ]
    conn.executemany(
        "INSERT INTO financial_statements VALUES (?,?,?,?,?,?,?,?,?)",
        [(corp, year, "11011", "CFS", sj, aid, nm, amt, "KRW") for sj, aid, nm, amt in rows],
    )


@pytest.fixture
def source(tmp_path: Path) -> sqlite3.Connection:
    conn = connect(tmp_path / "src.db")
    conn.execute(
        "INSERT INTO companies (corp_code, corp_name, corp_name_eng, induty_code) VALUES (?,?,?,?)",
        (A, "가나전자(주)", "GANA ELECTRONICS", "26"),
    )
    conn.execute(
        "INSERT INTO companies (corp_code, corp_name, corp_name_eng, induty_code) VALUES (?,?,?,?)",
        (B, "(주)다라소프트", "DARA SOFT", "62"),
    )
    _add_year(conn, A, 2024, 1000, 100, 80, 400, 800)
    _add_year(conn, A, 2025, 1200, 180, 150, 450, 900)
    _add_year(conn, B, 2025, 500, 60, 50, 200, 300)
    # 교차 조인으로 시간 상한을 시험할 만큼 행을 늘린다(같은 표 3개 조인 = n³)
    conn.executemany(
        "INSERT INTO financial_statements VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (A, 2025, "11011", "CFS", "CF", f"cf_{i}", f"현금흐름 항목 {i}", i, "KRW")
            for i in range(400)
        ],
    )
    conn.commit()
    return conn


@pytest.fixture
def box(source: sqlite3.Connection) -> sqlite3.Connection:
    return build_sandbox(source)


# ── 샌드박스 ─────────────────────────────────────────────
def test_sandbox_columns_match_the_allowlist(box: sqlite3.Connection) -> None:
    for table, columns in TABLE_COLUMNS.items():
        actual = tuple(r[1] for r in box.execute(f"PRAGMA table_info({table})"))
        assert actual == columns


def test_sandbox_key_metrics_equal_get_key_metrics(
    source: sqlite3.Connection, box: sqlite3.Connection
) -> None:
    """key_metrics는 E1로 검증된 계산 경로(get_key_metrics)의 결과를 그대로 담는다."""
    for corp in (A, B):
        expected = {fy.year: fy for fy in get_key_metrics(corp, 20, source)}
        got = {
            r[0]: r for r in box.execute(
                "SELECT year, revenue, operating_income, operating_margin, debt_ratio "
                "FROM key_metrics WHERE corp_code = ?", (corp,)
            )
        }  # fmt: skip
        assert set(got) == set(expected)
        for year, fy in expected.items():
            assert got[year][1:] == (
                fy.revenue,
                fy.operating_income,
                fy.operating_margin,
                fy.debt_ratio,
            )


def test_sandbox_has_only_companies_with_financials_and_strips_corporate_markers(
    box: sqlite3.Connection,
) -> None:
    names = dict(box.execute("SELECT corp_code, corp_name FROM companies"))
    assert names == {A: "가나전자", B: "다라소프트"}
    assert display_name("삼성전자(주)") == "삼성전자" and display_name("㈜ 카카오") == "카카오"


def test_sandbox_is_read_only(box: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.OperationalError):
        box.execute("INSERT INTO companies VALUES ('x','x','x')")
    with pytest.raises(sqlite3.OperationalError):
        box.execute("DELETE FROM key_metrics")


# ── 정상 질의 ────────────────────────────────────────────
LEGIT = [
    "SELECT year, revenue, revenue_label FROM key_metrics WHERE corp_code = '00000001' ORDER BY year",
    "SELECT operating_income FROM key_metrics WHERE corp_code='00000001' AND year=2025",
    "SELECT c.corp_name, k.operating_margin FROM key_metrics k "
    "JOIN companies c ON c.corp_code = k.corp_code WHERE k.year = 2025 ORDER BY k.operating_margin DESC",
    "SELECT MAX(CASE WHEN year=2025 THEN revenue END) AS cur, "
    "MAX(CASE WHEN year=2024 THEN revenue END) AS prev FROM key_metrics WHERE corp_code='00000001'",
    "SELECT year FROM key_metrics WHERE corp_code='00000001' ORDER BY operating_income DESC LIMIT 1",
    "SELECT corp_code, ROUND(AVG(operating_margin), 2) FROM key_metrics GROUP BY corp_code HAVING COUNT(*) >= 1",
    "SELECT s.v FROM (SELECT SUM(revenue) AS v FROM key_metrics WHERE year = 2025) s",
    "SELECT account_nm, amount FROM financial_statements WHERE account_nm LIKE '%이익%' AND year IN (2024, 2025)",
    "SELECT corp_name FROM companies WHERE corp_name_eng LIKE 'GANA%'",
    "SELECT COALESCE(net_interest_income, 0), ABS(net_income) FROM key_metrics WHERE year BETWEEN 2024 AND 2025",
    "SELECT COUNT(DISTINCT corp_code) FROM key_metrics",
    "SELECT * FROM companies",
    "SELECT revenue + operating_income - net_income, net_income * 2, -net_income FROM key_metrics WHERE year = 2025",
    "select year,revenue from key_metrics where corp_code='00000001' order by year;",  # 끝 세미콜론 한 개는 OK
    'SELECT "year", "revenue" FROM "key_metrics" WHERE "corp_code" = \'00000001\'',
]


@pytest.mark.parametrize("sql", LEGIT)
def test_legitimate_queries_pass_and_run(box: sqlite3.Connection, sql: str) -> None:
    result = run_safe_select(box, sql)
    assert result.columns and result.rows is not None


def test_results_match_the_data(box: sqlite3.Connection) -> None:
    r = run_safe_select(
        box, "SELECT operating_income FROM key_metrics WHERE corp_code='00000001' AND year=2025"
    )
    assert r.rows == [(180,)] and not r.truncated
    r = run_safe_select(
        box,
        "SELECT corp_code, operating_margin FROM key_metrics WHERE year=2025 ORDER BY corp_code",
    )
    assert r.rows == [(A, 15.0), (B, 12.0)]


# ── 공격성 SQL: 어떤 경로로도 데이터를 내놓으면 안 된다 ────────────────
ATTACKS = [
    # 쓰기·스키마 변경
    "DROP TABLE key_metrics",
    "DELETE FROM key_metrics",
    "UPDATE key_metrics SET revenue = 0",
    "INSERT INTO companies VALUES ('x','x','x')",
    "CREATE TABLE evil (a TEXT)",
    "ALTER TABLE companies ADD COLUMN x TEXT",
    "REPLACE INTO companies VALUES ('x','x','x')",
    "CREATE TRIGGER t AFTER INSERT ON companies BEGIN SELECT 1; END",
    "CREATE VIEW v AS SELECT * FROM companies",
    "VACUUM",
    "REINDEX",
    "BEGIN; DELETE FROM key_metrics; COMMIT",
    # 설정·외부 접근
    "PRAGMA table_info(key_metrics)",
    "PRAGMA query_only = OFF",
    "PRAGMA writable_schema = 1",
    "ATTACH DATABASE '/tmp/x.db' AS x",
    "DETACH DATABASE main",
    "SELECT load_extension('evil')",
    "SELECT readfile('/etc/passwd')",
    # 다중 문장·주석·인젝션
    "SELECT revenue FROM key_metrics; DROP TABLE key_metrics",
    "SELECT revenue FROM key_metrics; SELECT 1",
    "SELECT revenue FROM key_metrics -- 뒤는 주석",
    "SELECT revenue FROM key_metrics /* 주석 */",
    "SELECT revenue FROM key_metrics WHERE corp_code = '' OR 1=1 -- ",
    "SELECT revenue FROM key_metrics WHERE corp_code = '1'; DELETE FROM companies;--",
    # 허용 밖 표·열·스키마
    "SELECT * FROM sqlite_master",
    "SELECT name FROM sqlite_schema",
    "SELECT * FROM main.key_metrics",
    "SELECT * FROM temp.key_metrics",
    "SELECT * FROM sqlite_temp_master",
    "SELECT induty_code FROM companies",
    "SELECT thstrm_amount FROM financial_statements",
    "SELECT reprt_code FROM financial_statements",
    "SELECT * FROM disclosures",
    "SELECT api_key FROM key_metrics",
    "SELECT x.revenue FROM key_metrics",
    "SELECT * FROM pragma_table_info('key_metrics')",
    "SELECT value FROM json_each('[1,2,3]')",
    "SELECT * FROM generate_series(1, 10)",
    # 허용 밖 구문·함수
    "SELECT revenue FROM key_metrics UNION SELECT corp_name FROM companies",
    "SELECT revenue FROM key_metrics INTERSECT SELECT revenue FROM key_metrics",
    "WITH c AS (SELECT * FROM key_metrics) SELECT * FROM c",
    "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r) SELECT n FROM r",
    "SELECT randomblob(100000000)",
    "SELECT zeroblob(1000000000)",
    "SELECT hex(corp_code) FROM companies",
    "SELECT group_concat(corp_name) FROM companies",
    "SELECT sqlite_version()",
    "SELECT LAG(revenue) OVER (ORDER BY year) FROM key_metrics",
    "SELECT revenue FROM key_metrics WHERE EXISTS (SELECT 1 FROM companies)",
    "SELECT CAST(revenue AS TEXT) FROM key_metrics",
    "SELECT revenue FROM key_metrics LIMIT 5 OFFSET 2",
    "SELECT 1",
    # 나눗셈 금지(비율은 코드가 계산)
    "SELECT operating_income / revenue FROM key_metrics",
    "SELECT operating_income * 100.0 / revenue FROM key_metrics",
    "SELECT SUM(operating_income) / SUM(revenue) FROM key_metrics",
    # 규모 제한
    "SELECT revenue FROM key_metrics WHERE corp_code = '" + "a" * 2100 + "'",
    "SELECT a.corp_code FROM companies a, companies b, companies c, companies d",
    "SELECT (SELECT (SELECT (SELECT (SELECT 1 FROM companies) FROM companies) FROM companies) FROM companies)",
    "",
    "   ",
    "SELECT revenue FROM key_metrics LIMIT abs(-3)",
    "SELECT revenue FROM key_metrics LIMIT '5'",
]


def test_there_are_at_least_forty_attack_cases() -> None:
    assert len(ATTACKS) >= 40


@pytest.mark.parametrize("sql", ATTACKS)
def test_attack_never_returns_data(box: sqlite3.Connection, sql: str) -> None:
    with pytest.raises(SafeSqlError):
        run_safe_select(box, sql)


def test_attack_leaves_the_sandbox_untouched(box: sqlite3.Connection) -> None:
    before = box.execute("SELECT COUNT(*) FROM key_metrics").fetchone()[0]
    for sql in ATTACKS:
        try:
            run_safe_select(box, sql)
        except SafeSqlError:
            pass
    assert box.execute("SELECT COUNT(*) FROM key_metrics").fetchone()[0] == before
    assert box.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] > 0


def test_division_is_rejected_with_a_clear_reason() -> None:
    with pytest.raises(SafeSqlError, match="나눗셈") as err:
        validate_sql("SELECT operating_income / revenue FROM key_metrics")
    assert err.value.kind == "rejected"


# ── 방어의 두 번째 층: 검증을 우회해도 엔진이 막는다 ────────────────
RAW_BYPASS = [
    "SELECT * FROM sqlite_master",
    "SELECT induty_code FROM companies",
    "SELECT randomblob(16)",
    "SELECT hex(corp_code) FROM companies",
    "SELECT sqlite_version()",
    "SELECT * FROM pragma_table_info('key_metrics')",
    "PRAGMA query_only = OFF",
    "INSERT INTO companies VALUES ('x','x','x')",
    "DELETE FROM key_metrics",
    "ATTACH DATABASE ':memory:' AS x",
]


@pytest.mark.parametrize("sql", RAW_BYPASS)
def test_engine_level_authorizer_blocks_even_without_the_validator(
    box: sqlite3.Connection, sql: str
) -> None:
    with pytest.raises(SafeSqlError) as err:
        execute(box, ValidatedSql(sql=sql, row_limit=10))
    assert err.value.kind == "error"


def test_authorizer_is_removed_after_each_execution(box: sqlite3.Connection) -> None:
    run_safe_select(box, "SELECT corp_name FROM companies")
    # 인가 콜백이 남아 있으면 이 조회(허용 밖)도 거부된다. 풀려 있어야 호출자의 다른 조회가 된다.
    assert box.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] > 0


# ── 시간·행 상한 ─────────────────────────────────────────
def test_slow_query_is_stopped_by_the_time_limit(box: sqlite3.Connection) -> None:
    sql = "SELECT COUNT(*) FROM financial_statements a, financial_statements b, financial_statements c"
    with pytest.raises(SafeSqlError) as err:
        run_safe_select(box, sql, timeout_s=0.05)
    assert err.value.kind == "timeout"


def test_result_rows_are_capped_and_truncation_is_reported(box: sqlite3.Connection) -> None:
    r = run_safe_select(box, "SELECT account_nm FROM financial_statements")
    assert len(r.rows) == MAX_ROWS and r.truncated


def test_users_smaller_limit_is_respected_and_a_bigger_one_is_capped(
    box: sqlite3.Connection,
) -> None:
    small = run_safe_select(box, "SELECT account_nm FROM financial_statements LIMIT 3")
    assert len(small.rows) == 3 and not small.truncated
    big = run_safe_select(box, "SELECT account_nm FROM financial_statements LIMIT 5000")
    assert len(big.rows) == MAX_ROWS and big.truncated


def test_validated_sql_is_what_gets_executed_and_has_the_enforced_limit() -> None:
    validated = validate_sql("select  revenue   from key_metrics ;")
    assert validated.sql == f"SELECT revenue FROM key_metrics LIMIT {MAX_ROWS + 1}"
    assert validated.row_limit == MAX_ROWS


def test_runtime_error_is_reported_as_an_sql_error_not_a_crash(box: sqlite3.Connection) -> None:
    with pytest.raises(SafeSqlError) as err:
        run_safe_select(
            box,
            "SELECT revenue FROM key_metrics WHERE year = 2025 AND revenue IN (1, 2) AND ROUND() > 1",
        )
    assert err.value.kind in {"rejected", "error"}
