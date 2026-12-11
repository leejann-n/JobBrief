"""브리프 구성 요소: 리스크·사업 방향, 갭 분석."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from jobbrief.schemas.citation import Citation
from jobbrief.schemas.company import CompanySnapshot
from jobbrief.schemas.news import NewsDigest
from jobbrief.schemas.posting import PostingAnalysis


class RiskItem(BaseModel):
    """리스크 또는 사업 방향 항목. 인용이 최소 1개 있어야 한다."""

    title: str
    description: str
    relevance_to_job: str | None = None
    citations: list[Citation] = Field(min_length=1)


class RiskAnalysis(BaseModel):
    """사업보고서 기반 분석 결과. 보고서가 없으면 `available=False`와 빈 목록."""

    risks: list[RiskItem] = Field(default_factory=list)
    business_direction: list[RiskItem] = Field(default_factory=list)
    available: bool = True
    report_year: int | None = None


class GapItem(BaseModel):
    """요구 역량 한 개에 대한 갭 판정."""

    requirement: str
    strength: Literal["strong", "partial", "none"]
    evidence_experience_ids: list[str] = Field(default_factory=list)
    reasoning: str
    suggestion: str | None = None  # partial/none일 때 보완 방법


class GapAnalysis(BaseModel):
    """갭 분석 결과."""

    gaps: list[GapItem]
    fit_summary: str


class JobBrief(BaseModel):
    """공고 + 경험 DB로 만든 지원 준비 브리프."""

    id: str
    created_at: datetime
    posting: PostingAnalysis
    company: CompanySnapshot
    news: NewsDigest  # 주제 + 실제 커버 기간("최근 N일 뉴스 기준" 표시용)
    risks: list[RiskItem] = Field(default_factory=list)
    business_direction: list[RiskItem] = Field(default_factory=list)
    report_year: int | None = None  # 리스크·사업 방향의 근거가 된 사업보고서 연도
    gaps: list[GapItem] = Field(default_factory=list)
    fit_summary: str = ""
    data_availability: dict[str, bool] = Field(
        default_factory=dict
    )  # dart, report, news, experiences
    errors: dict[str, str] = Field(default_factory=dict)  # 실패한 노드 → 오류 메시지
    timings: dict[str, float] = Field(default_factory=dict)  # 노드별 소요 시간(초)
