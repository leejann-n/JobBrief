"""재무 질의용 샌드박스: 허용한 데이터만 복사한 메모리 DB.

실제 DB(`jobbrief.db`)에는 회사 12만 곳의 개황과 공시 목록 등이 있다. 자연어 질의가 만든 SQL은
그 DB가 아니라 **필요한 표만 복사한 메모리 DB**에서 실행한다. 그러면 허용 목록 밖의 표·열은
존재하지 않고, 영업이익률·부채비율은 E1에서 검증된 `get_key_metrics()` 결과를 `key_metrics`에
담아 SQL이 정의를 다시 쓰지 않아도 된다.
"""

from __future__ import annotations

import re
import sqlite3

from jobbrief.db.metrics import BUSINESS_REPORT, get_key_metrics

# 허용 목록의 단일 출처: 표·열 이름은 여기서만 정하고, DDL·SQL 검증·프롬프트 카드가 모두 이를 쓴다.
TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "companies": ("corp_code", "corp_name", "corp_name_eng"),
    "key_metrics": (
        "corp_code",
        "year",
        "fs_div",
        "revenue",
        "operating_income",
        "net_income",
        "net_income_owners",
        "total_assets",
        "total_liabilities",
        "total_equity",
        "net_interest_income",
        "operating_margin",
        "debt_ratio",
        "revenue_is_proxy",
        "revenue_label",
    ),
    "financial_statements": (
        "corp_code",
        "year",
        "fs_div",
        "sj_div",
        "account_id",
        "account_nm",
        "amount",
    ),
}
_DDL = """
CREATE TABLE companies (corp_code TEXT PRIMARY KEY, corp_name TEXT, corp_name_eng TEXT);
CREATE TABLE key_metrics (
  corp_code TEXT, year INTEGER, fs_div TEXT,
  revenue INTEGER, operating_income INTEGER, net_income INTEGER, net_income_owners INTEGER,
  total_assets INTEGER, total_liabilities INTEGER, total_equity INTEGER,
  net_interest_income INTEGER, operating_margin REAL, debt_ratio REAL,
  revenue_is_proxy INTEGER, revenue_label TEXT
);
CREATE TABLE financial_statements (
  corp_code TEXT, year INTEGER, fs_div TEXT, sj_div TEXT,
  account_id TEXT, account_nm TEXT, amount INTEGER
);
"""
YEARS_LOOKUP = 20  # 적재된 사업연도를 모두 훑기 위한 상한
_NAME_NOISE_RE = re.compile(r"\(주\)|㈜|주식회사|\s+")


def display_name(corp_name: str | None) -> str:
    """'삼성전자(주)' → '삼성전자'. 회사 이름의 법인 표기와 공백만 걷어 낸다."""
    return _NAME_NOISE_RE.sub("", corp_name or "")


def build_sandbox(source: sqlite3.Connection) -> sqlite3.Connection:
    """`source`(읽기 전용 실제 DB)에서 허용 표를 복사한 메모리 DB를 만들어 `query_only`로 잠근다.

    재무제표가 적재된 회사만 담는다(사업보고서 `11011` 기준). 열 이름은 `TABLE_COLUMNS`와 같다.
    """
    box = sqlite3.connect(":memory:")
    box.executescript(_DDL)
    corps = source.execute(
        """
        SELECT DISTINCT f.corp_code, c.corp_name, c.corp_name_eng
        FROM financial_statements f LEFT JOIN companies c ON c.corp_code = f.corp_code
        WHERE f.reprt_code = ?
        ORDER BY f.corp_code
        """,
        (BUSINESS_REPORT,),
    ).fetchall()
    box.executemany(
        "INSERT INTO companies VALUES (?, ?, ?)",
        [(r[0], display_name(r[1]) or r[0], r[2]) for r in corps],
    )
    for corp_code, _, _ in corps:
        for fy in get_key_metrics(corp_code, YEARS_LOOKUP, source):
            box.execute(
                "INSERT INTO key_metrics VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    corp_code,
                    fy.year,
                    fy.fs_div,
                    fy.revenue,
                    fy.operating_income,
                    fy.net_income,
                    fy.net_income_owners,
                    fy.total_assets,
                    fy.total_liabilities,
                    fy.total_equity,
                    fy.net_interest_income,
                    fy.operating_margin,
                    fy.debt_ratio,
                    int(fy.revenue_is_proxy),
                    fy.revenue_label,
                ),
            )
    box.executemany(
        "INSERT INTO financial_statements VALUES (?,?,?,?,?,?,?)",
        source.execute(
            """
            SELECT corp_code, bsns_year, fs_div, sj_div, account_id, account_nm, thstrm_amount
            FROM financial_statements WHERE reprt_code = ?
            """,
            (BUSINESS_REPORT,),
        ).fetchall(),
    )
    box.commit()
    box.execute("PRAGMA query_only = ON")
    return box
