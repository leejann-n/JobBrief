"""기업 스냅샷: 기업개황 + 최근 3년 재무(코드가 표·증감률 계산) + LLM 요약."""

from __future__ import annotations

import json
import logging
import re
import sqlite3

from pydantic import BaseModel

from jobbrief.data.dart.corp_codes import pick_unique_candidate, search_company
from jobbrief.db.metrics import get_key_metrics
from jobbrief.llm.client import LLMClient
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.company import CompanySnapshot, FinancialYear

logger = logging.getLogger(__name__)

SNAPSHOT_YEARS = 3
NO_DATA = "데이터 없음"
FS_LABEL = {"CFS": "연결재무제표", "OFS": "별도재무제표"}
_NUM_RE = re.compile(r"\d[\d,]*\.?\d*")
_YMD_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?!\d)")
_TOLERANCE = 0.02  # 요약의 반올림 표기를 허용하는 상대 오차


class _SnapshotResponse(BaseModel):
    summary: str
    talking_points: list[str]


# ── 표 만들기(숫자는 모두 코드가 계산) ──────────────────────────────
def format_amount(won: int | None) -> str:
    """원 단위 금액을 '조 원'/'억 원'으로. None이면 '데이터 없음'."""
    if won is None:
        return NO_DATA
    if abs(won) >= 10**12:
        return f"{won / 10**12:,.2f}조 원"
    if abs(won) >= 10**8:
        return f"{won / 10**8:,.0f}억 원"
    return f"{won:,}원"


def growth_percent(current: int | None, previous: int | None) -> float | None:
    """전년 대비 증감률(%). 전기가 0 이하이거나 값이 없으면 None(산출 불가)."""
    if current is None or previous is None or previous <= 0:
        return None
    return round((current - previous) / previous * 100, 1)


def _pct(value: float | None) -> str:
    return NO_DATA if value is None else f"{value:+.1f}%"


def _ratio(value: float | None) -> str:
    return NO_DATA if value is None else f"{value:.1f}%"


def format_financials_table(financials: list[FinancialYear]) -> str:
    """연도 오름차순 마크다운 표. 증감률 행은 코드가 계산한 값이다."""
    years = sorted(financials, key=lambda f: f.year)
    if not years:
        return NO_DATA
    prev = {y.year: years[i - 1] if i else None for i, y in enumerate(years)}

    def row(label: str, cells: list[str]) -> str:
        return f"| {label} | " + " | ".join(cells) + " |"

    lines = [
        row("항목", [f"{y.year}년" for y in years]),
        row("---", ["---"] * len(years)),
        row("매출액", [format_amount(y.revenue) for y in years]),
        row("영업이익", [format_amount(y.operating_income) for y in years]),
        row("당기순이익", [format_amount(y.net_income) for y in years]),
    ]
    if any(y.net_interest_income is not None for y in years):
        lines.append(row("순이자이익", [format_amount(y.net_interest_income) for y in years]))
    lines += [
        row("영업이익률", [_ratio(y.operating_margin) for y in years]),
        row("부채비율", [_ratio(y.debt_ratio) for y in years]),
        row(
            "매출 증감률(전년비)",
            [
                _pct(growth_percent(y.revenue, p.revenue) if (p := prev[y.year]) else None)
                for y in years
            ],
        ),
        row(
            "영업이익 증감률(전년비)",
            [
                _pct(
                    growth_percent(y.operating_income, p.operating_income)
                    if (p := prev[y.year])
                    else None
                )
                for y in years
            ],
        ),
    ]
    return "\n".join(lines)


def describe_substitutions(financials: list[FinancialYear]) -> str:
    """대체 계정 사용 내역 문구(없으면 '없음')."""
    notes = [
        f"{y.year}년 매출액은 '{y.revenue_label}' 기준"
        for y in sorted(financials, key=lambda f: f.year)
        if y.revenue_is_proxy and y.revenue_label
    ]
    notes += [
        f"{y.year}년: {y.revenue_label}"
        for y in sorted(financials, key=lambda f: f.year)
        if not y.revenue_is_proxy and y.revenue is None and y.revenue_label
    ]
    return "; ".join(notes) or "없음"


def find_untraceable_numbers(summary: str, table: str) -> list[str]:
    """요약의 숫자 중 표에서 찾을 수 없는 것(반올림 오차 2% 허용). 연도·한 자리 수는 제외."""

    def values(text: str) -> list[float]:
        out = []
        for tok in _NUM_RE.findall(text):
            try:
                out.append(float(tok.replace(",", "").rstrip(".")))
            except ValueError:
                continue
        return out

    table_values = values(table)
    # 개황의 YYYYMMDD(예: 설립일 19671229)는 요약에서 "12월 29일"처럼 쪼개 쓰이므로
    # 연·월·일도 허용한다.
    for ymd in _YMD_RE.findall(table):
        table_values.extend([float(ymd[:4]), float(ymd[4:6]), float(ymd[6:])])
    missing = []
    for tok in _NUM_RE.findall(summary):
        try:
            x = float(tok.replace(",", "").rstrip("."))
        except ValueError:
            continue
        if x < 10 or 1900 <= x <= 2100:
            continue
        if not any(abs(x - t) <= max(abs(t) * _TOLERANCE, 0.5) for t in table_values):
            missing.append(tok)
    return missing


# ── 데이터 로드 ──────────────────────────────────────────
def load_company_data(
    corp_code: str, conn: sqlite3.Connection | None = None
) -> tuple[dict[str, str | None], list[FinancialYear]]:
    """DB에서 기업개황(profile)과 최근 3년 지표(최신 먼저)를 읽는다."""
    own = conn is None
    if conn is None:
        from jobbrief.db.connection import connect_readonly

        conn = connect_readonly()
    try:
        row = conn.execute(
            "SELECT corp_name, ceo_nm, est_dt, induty_code, adres, hm_url, stock_code "
            "FROM companies WHERE corp_code = ?",
            (corp_code,),
        ).fetchone()
        profile: dict[str, str | None] = {}
        if row is not None:
            profile = {
                "회사명": row[0],
                "대표자": row[1],
                "설립일": row[2],
                "업종코드": row[3],
                "주소": row[4],
                "홈페이지": row[5],
                "상장": "상장" if row[6] else "비상장",
            }
        return profile, get_key_metrics(corp_code, SNAPSHOT_YEARS, conn)
    finally:
        if own:
            conn.close()


def find_corp_code(name: str, conn: sqlite3.Connection | None = None) -> str | None:
    """회사명으로 고유번호를 하나로 특정한다. 후보가 없거나 여럿이면 None."""
    own = conn is None
    if conn is None:
        from jobbrief.db.connection import connect_readonly

        conn = connect_readonly()
    try:
        chosen = pick_unique_candidate(search_company(conn, name))
    finally:
        if own:
            conn.close()
    return chosen.corp_code if chosen else None


def build_company_snapshot(
    corp_code: str | None,
    *,
    llm: LLMClient,
    conn: sqlite3.Connection | None = None,
) -> CompanySnapshot:
    """기업 스냅샷을 만든다(LLM 1회).

    corp_code가 없거나 재무 데이터가 없으면 LLM 호출 없이 `available=False`.
    """
    if not corp_code:
        return CompanySnapshot(corp_code=None, available=False)
    profile, financials = load_company_data(corp_code, conn)
    if not financials:
        logger.warning("재무 데이터가 없습니다: %s", corp_code)
        return CompanySnapshot(corp_code=corp_code, profile=profile, available=False)

    table = format_financials_table(financials)
    latest = max(financials, key=lambda f: f.year)
    prompt = load_prompt(
        "analysis/company_snapshot.md",
        profile_json=json.dumps(profile, ensure_ascii=False),
        financials_table=table,
        fs_basis=FS_LABEL[latest.fs_div],
        substitutions=describe_substitutions(financials),
    )
    response = llm.complete_json(prompt.system, prompt.user, _SnapshotResponse)
    # 개황(설립일·업종코드 등)의 숫자도 입력 근거이므로 함께 대조한다.
    for token in find_untraceable_numbers(response.summary, f"{table}\n{json.dumps(profile)}"):
        logger.warning("요약의 숫자가 표에서 확인되지 않습니다: %s", token)
    return CompanySnapshot(
        corp_code=corp_code,
        profile=profile,
        financials=financials,
        fs_basis=latest.fs_div,
        summary=response.summary.strip(),
        talking_points=[p.strip() for p in response.talking_points if p.strip()],
        available=True,
    )
