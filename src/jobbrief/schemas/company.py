"""기업·재무 스키마."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from jobbrief.schemas.citation import Citation


class CompanyCandidate(BaseModel):
    """회사명 검색 결과 후보."""

    corp_code: str
    corp_name: str
    stock_code: str | None = None
    score: float = 100.0
    match_type: Literal["exact", "normalized", "prefix", "fuzzy"] = "exact"

    @property
    def is_listed(self) -> bool:
        """상장사 여부(종목코드 보유)."""
        return bool(self.stock_code)


class FinancialYear(BaseModel):
    """사업연도별 핵심 재무 지표. 금액은 원 단위, 비율은 % (코드에서 계산)."""

    year: int
    fs_div: Literal["CFS", "OFS"]  # 연결/별도
    revenue: int | None = None
    operating_income: int | None = None
    net_income: int | None = None  # 총 당기순이익(ProfitLoss)
    net_income_owners: int | None = None  # 지배기업 소유주 귀속
    total_assets: int | None = None
    total_liabilities: int | None = None
    total_equity: int | None = None
    net_interest_income: int | None = None  # 순이자이익(금융업일 때만 채움)
    operating_margin: float | None = None
    debt_ratio: float | None = None
    revenue_is_proxy: bool = False  # 매출액 대신 대체 계정(영업수익 등)을 썼는지
    revenue_label: str | None = None  # 매출로 사용한 계정명, 금융업 매출 없음이면 안내 문구


class CompanySnapshot(BaseModel):
    """기업 요약: 기업개황 + 최근 재무 + LLM 요약(숫자는 `financials`에서만 인용)."""

    corp_code: str | None = None
    profile: dict[str, str | None] = {}
    financials: list[FinancialYear] = []  # 최신 먼저
    fs_basis: Literal["CFS", "OFS"] | None = None
    business_overview: str = ""  # 무슨 사업을 하는 회사인지(사업보고서 II.1 근거, 2문장)
    overview_citations: list[Citation] = Field(default_factory=list)
    summary: str = ""  # 실적 흐름 해석
    talking_points: list[str] = []
    available: bool = False  # 재무 데이터가 있어 요약했는지
