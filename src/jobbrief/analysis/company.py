"""기업 스냅샷: 기업개황 + 최근 3년 재무(코드가 표·증감률 계산) + LLM 요약."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from typing import Any

from pydantic import BaseModel, Field

from jobbrief.analysis.amounts import humanize_amounts
from jobbrief.data.dart.corp_codes import pick_unique_candidate, search_company
from jobbrief.db.metrics import get_key_metrics, is_financial_industry
from jobbrief.llm.client import LLMClient
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.company import CompanySnapshot, FinancialYear
from jobbrief.schemas.report import RetrievedChunk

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
    business_overview: str = ""
    overview_chunk_ids: list[str] = Field(default_factory=list)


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


HOLDING_INDUSTRY_CODE = "64992"  # 지주회사: 금융·일반 지주가 같은 코드를 쓴다
DEBT_RATIO_NOTE = (
    "금융업은 예금·보험부채가 부채에 잡혀 부채비율을 비금융 회사와 비교할 수 없습니다."
)


def debt_ratio_note(company: CompanySnapshot) -> str | None:
    """금융업이면 부채비율 옆에 붙일 주석. 지주회사는 순이자이익이 있을 때만 금융업으로 본다."""
    code = (company.profile.get("업종코드") or "").strip()
    years = company.financials
    if not is_financial_industry(code) or all(y.debt_ratio is None for y in years):
        return None
    if code == HOLDING_INDUSTRY_CODE and all(y.net_interest_income is None for y in years):
        return None
    return DEBT_RATIO_NOTE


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


PROMPT_HIDDEN_PROFILE_KEYS = ("업종코드",)  # 의미 없는 코드가 요약에 새어 나오는 것을 막는다
NO_CHUNKS = "(없음)"


def _fetch_overview_chunks(retriever: Any | None, corp_code: str) -> list[RetrievedChunk]:
    """사업의 개요 청크. 검색기가 없거나 `retrieve_overview`가 없거나 실패하면 빈 목록."""
    fetch = getattr(retriever, "retrieve_overview", None)
    if fetch is None:
        return []
    try:
        return list(fetch(corp_code))
    except Exception:  # 개요가 없어도 재무 요약은 만들어야 한다
        logger.exception("사업의 개요 검색 실패(무시): %s", corp_code)
        return []


def _overview_citations(ids: list[str], chunks: list[RetrievedChunk]) -> list[Citation]:
    """입력 청크에 있는 ID만 인용으로 바꾼다(중복 제거)."""
    pool = {c.chunk_id: c for c in chunks}
    out: list[Citation] = []
    for chunk_id in dict.fromkeys(ids):
        if chunk_id in pool:
            out.append(pool[chunk_id].to_citation())
        else:
            logger.warning("LLM이 입력에 없는 chunk_id를 냈습니다: %r", chunk_id)
    return out


def build_company_snapshot(
    corp_code: str | None,
    *,
    llm: LLMClient,
    conn: sqlite3.Connection | None = None,
    retriever: Any | None = None,
) -> CompanySnapshot:
    """기업 스냅샷을 만든다(LLM 1회).

    corp_code가 없거나 재무 데이터가 없으면 LLM 호출 없이 `available=False`.
    `retriever`에 사업보고서가 색인되어 있으면 '사업의 개요'로 사업 설명(2문장, 인용 포함)을 쓴다.
    """
    if not corp_code:
        return CompanySnapshot(corp_code=None, available=False)
    profile, financials = load_company_data(corp_code, conn)
    if not financials:
        logger.warning("재무 데이터가 없습니다: %s", corp_code)
        return CompanySnapshot(corp_code=corp_code, profile=profile, available=False)

    table = format_financials_table(financials)
    latest = max(financials, key=lambda f: f.year)
    overview_chunks = _fetch_overview_chunks(retriever, corp_code)
    prompt_profile = {k: v for k, v in profile.items() if k not in PROMPT_HIDDEN_PROFILE_KEYS}
    prompt = load_prompt(
        "analysis/company_snapshot.md",
        profile_json=json.dumps(prompt_profile, ensure_ascii=False),
        overview_chunks="\n\n".join(
            f"[{c.chunk_id}] ({c.location}) {c.text.strip()}" for c in overview_chunks
        )
        or NO_CHUNKS,
        financials_table=table,
        fs_basis=FS_LABEL[latest.fs_div],
        substitutions=describe_substitutions(financials),
    )
    response = llm.complete_json(prompt.system, prompt.user, _SnapshotResponse)
    # 개황(설립일·업종코드 등)의 숫자도 입력 근거이므로 함께 대조한다.
    summary = humanize_amounts(response.summary.strip())
    for token in find_untraceable_numbers(summary, f"{table}\n{json.dumps(profile)}"):
        logger.warning("요약의 숫자가 표에서 확인되지 않습니다: %s", token)
    overview = humanize_amounts(response.business_overview.strip())
    overview_cites = _overview_citations(response.overview_chunk_ids, overview_chunks)
    if overview and not overview_cites:  # 근거 없는 주장 금지: 인용이 없으면 사업 설명을 버린다
        logger.warning("사업 설명에 유효한 인용이 없어 제거합니다")
        overview = ""
    chunk_text = "\n".join(c.text for c in overview_chunks)
    for token in find_untraceable_numbers(overview, chunk_text):
        logger.warning("사업 설명의 숫자가 발췌에서 확인되지 않습니다: %s", token)
    return CompanySnapshot(
        corp_code=corp_code,
        profile=profile,
        financials=financials,
        fs_basis=latest.fs_div,
        business_overview=overview,
        overview_citations=overview_cites if overview else [],
        summary=summary,
        talking_points=[humanize_amounts(p.strip()) for p in response.talking_points if p.strip()],
        available=True,
    )
