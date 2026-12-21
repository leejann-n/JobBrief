"""핵심 재무 지표 계산. 계정 매칭 규칙은 이 파일의 상수 한 곳에만 둔다."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from jobbrief.schemas.company import FinancialYear

BUSINESS_REPORT = "11011"

# ── 계정 매칭 규칙 ───────────────────────────────────────
# 순서: account_id 후보(표준 코드만) → account_nm 후보. 손익은 IS 우선, 없으면 CIS.
STANDARD_ID_PREFIXES = ("ifrs-full_", "ifrs_", "dart_")
PL_SJ_DIVS = ("IS", "CIS")
BS_SJ_DIVS = ("BS",)

# 금융업: KSIC 64(금융업) 65(보험·연금) 66(금융·보험 관련 서비스)
FINANCIAL_INDUSTRY_PREFIXES = ("64", "65", "66")


@dataclass(frozen=True)
class Rule:
    """지표 하나의 매칭 규칙."""

    ids: tuple[str, ...]
    names: tuple[str, ...]


REVENUE_GENERAL = Rule(
    ids=("ifrs-full_Revenue", "ifrs_Revenue"),
    names=("매출액", "수익(매출액)", "매출", "매출총액"),
)
# 비금융 지주사 등: 일반 후보 실패 시에만 대체(플래그·라벨 남김)
REVENUE_FALLBACK_NONFINANCIAL = Rule(ids=(), names=("영업수익",))
# 금융업: 합계형 계정(영업수익/순영업수익)만 매출로 인정하고 proxy로 표시한다.
# 없으면 revenue=None. 이자수익·보험수익 등 개별 수익 항목은 회사마다 달라 쓰지 않는다
# (KB금융 실응답: 영업수익 없음, '보험수익'은 id가 다른 계정이 2개).
REVENUE_FINANCIAL = Rule(ids=(), names=("영업수익", "순영업수익"))
REVENUE_FINANCIAL_MISSING_LABEL = "금융업: 매출 계정 없음"
# 금융업 순이자이익 (KB금융: ifrs-full_InterestRevenueExpense = 순이자손익)
NET_INTEREST_INCOME = Rule(
    ids=("ifrs-full_InterestRevenueExpense",),
    names=("순이자손익", "순이자이익"),
)
OPERATING_INCOME = Rule(
    ids=("dart_OperatingIncomeLoss", "ifrs-full_ProfitLossFromOperatingActivities"),
    names=("영업이익", "영업이익(손실)", "영업손익"),
)
NET_INCOME = Rule(
    ids=("ifrs-full_ProfitLoss",),
    names=("당기순이익", "당기순이익(손실)", "연결당기순이익", "당기순손익"),
)
NET_INCOME_OWNERS = Rule(
    ids=("ifrs-full_ProfitLossAttributableToOwnersOfParent",),
    names=(
        "지배기업의 소유주에게 귀속되는 당기순이익(손실)",
        "지배기업 소유주지분",
        "지배기업소유주지분",
    ),
)
TOTAL_ASSETS = Rule(ids=("ifrs-full_Assets",), names=("자산총계",))
TOTAL_LIABILITIES = Rule(ids=("ifrs-full_Liabilities",), names=("부채총계",))
TOTAL_EQUITY = Rule(ids=("ifrs-full_Equity",), names=("자본총계",))

# (sj_div, account_id, account_nm, amount)
Row = tuple[str, str | None, str | None, int | float | None]

_NUM_PREFIX_RE = re.compile(r"^[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩIVX\d]+\.\s*")


def is_standard_account_id(account_id: str | None) -> bool:
    """표준 계정 코드 여부. '-표준계정코드 미사용-' 등은 False."""
    return bool(account_id) and account_id.startswith(STANDARD_ID_PREFIXES)  # type: ignore[union-attr]


def normalize_account_name(name: str | None) -> str:
    """공백과 'Ⅰ.' 같은 번호 접두사를 제거해 비교용 문자열로 만든다."""
    return re.sub(r"\s+", "", _NUM_PREFIX_RE.sub("", (name or "").strip()))


def is_financial_industry(induty_code: str | None) -> bool:
    """업종코드(KSIC)가 금융업(64~66)인지."""
    return bool(induty_code) and induty_code.strip().startswith(FINANCIAL_INDUSTRY_PREFIXES)  # type: ignore[union-attr]


def find_account(
    rows: list[Row], sj_divs: tuple[str, ...], rule: Rule
) -> tuple[int | float, str] | None:
    """규칙으로 (금액, 매칭된 계정명)을 찾는다. 못 찾으면 None. 금액이 None인 행은 건너뛴다."""
    for sj in sj_divs:
        scoped = [r for r in rows if r[0] == sj and r[3] is not None]
        for cand in rule.ids:
            for _, aid, anm, amount in scoped:
                if is_standard_account_id(aid) and aid == cand:
                    return amount, anm or cand  # type: ignore[return-value]
        for cand in rule.names:
            target = normalize_account_name(cand)
            for _, _, anm, amount in scoped:
                if normalize_account_name(anm) == target:
                    return amount, anm or cand  # type: ignore[return-value]
    return None


def _pick_revenue(rows: list[Row], financial: bool) -> tuple[int | None, bool, str | None]:
    """매출액과 (대체 여부, 사용한 계정명)을 결정한다."""
    if financial:
        hit = find_account(rows, PL_SJ_DIVS, REVENUE_FINANCIAL)
        if hit:
            return int(hit[0]), True, hit[1]
        return None, False, REVENUE_FINANCIAL_MISSING_LABEL
    hit = find_account(rows, PL_SJ_DIVS, REVENUE_GENERAL)
    if hit:
        return int(hit[0]), False, hit[1]
    hit = find_account(rows, PL_SJ_DIVS, REVENUE_FALLBACK_NONFINANCIAL)
    if hit:
        return int(hit[0]), True, hit[1]
    return None, False, None


def _amount(rows: list[Row], sj_divs: tuple[str, ...], rule: Rule) -> int | None:
    hit = find_account(rows, sj_divs, rule)
    return int(hit[0]) if hit else None


def ratio_percent(numerator: int | None, denominator: int | None) -> float | None:
    """numerator/denominator×100(소수 2자리). 값이 없거나 분모가 0이면 None."""
    if numerator is None or denominator is None or denominator == 0:
        return None
    return round(numerator / denominator * 100, 2)


def build_financial_year(
    year: int, fs_div: str, rows: list[Row], *, financial: bool = False
) -> FinancialYear:
    """한 사업연도의 계정 행들로 FinancialYear를 만든다(비율은 코드로 계산)."""
    revenue, is_proxy, label = _pick_revenue(rows, financial)
    operating_income = _amount(rows, PL_SJ_DIVS, OPERATING_INCOME)
    liabilities = _amount(rows, BS_SJ_DIVS, TOTAL_LIABILITIES)
    equity = _amount(rows, BS_SJ_DIVS, TOTAL_EQUITY)
    return FinancialYear(
        year=year,
        fs_div=fs_div,  # type: ignore[arg-type]
        revenue=revenue,
        operating_income=operating_income,
        net_income=_amount(rows, PL_SJ_DIVS, NET_INCOME),
        net_income_owners=_amount(rows, PL_SJ_DIVS, NET_INCOME_OWNERS),
        total_assets=_amount(rows, BS_SJ_DIVS, TOTAL_ASSETS),
        total_liabilities=liabilities,
        total_equity=equity,
        net_interest_income=(_amount(rows, PL_SJ_DIVS, NET_INTEREST_INCOME) if financial else None),
        operating_margin=ratio_percent(operating_income, revenue),
        debt_ratio=ratio_percent(liabilities, equity),
        revenue_is_proxy=is_proxy and revenue is not None,
        revenue_label=label,
    )


def get_key_metrics(
    corp_code: str, years: int, conn: sqlite3.Connection | None = None
) -> list[FinancialYear]:
    """최근 `years`개 사업연도 핵심 지표(최신 먼저). 연도별 연결(CFS) 우선, 없으면 별도(OFS)."""
    own = conn is None
    if conn is None:
        from jobbrief.db.connection import connect_readonly

        conn = connect_readonly()
    try:
        row = conn.execute(
            "SELECT induty_code FROM companies WHERE corp_code = ?", (corp_code,)
        ).fetchone()
        financial = is_financial_industry(row[0] if row else None)
        year_rows = conn.execute(
            """
            SELECT bsns_year,
                   MAX(CASE WHEN fs_div = 'CFS' THEN 1 ELSE 0 END) AS has_cfs
            FROM financial_statements
            WHERE corp_code = ? AND reprt_code = ?
            GROUP BY bsns_year ORDER BY bsns_year DESC LIMIT ?
            """,
            (corp_code, BUSINESS_REPORT, years),
        ).fetchall()
        result: list[FinancialYear] = []
        for year, has_cfs in year_rows:
            fs_div = "CFS" if has_cfs else "OFS"
            rows = [
                tuple(r)
                for r in conn.execute(
                    """
                    SELECT sj_div, account_id, account_nm, thstrm_amount
                    FROM financial_statements
                    WHERE corp_code = ? AND bsns_year = ? AND reprt_code = ? AND fs_div = ?
                      AND sj_div IN ('BS', 'IS', 'CIS')
                    """,
                    (corp_code, year, BUSINESS_REPORT, fs_div),
                )
            ]
            result.append(build_financial_year(year, fs_div, rows, financial=financial))  # type: ignore[arg-type]
        return result
    finally:
        if own:
            conn.close()
