"""브리프 구성 요소: 리스크·사업 방향, 갭 분석."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from jobbrief.schemas.citation import Citation
from jobbrief.schemas.company import CompanySnapshot
from jobbrief.schemas.news import NewsDigest
from jobbrief.schemas.posting import PostingAnalysis

# 갭 판정의 표시 이름. 화면·다운로드·LLM 입력이 같이 쓴다
STRENGTH_LABEL = {"strong": "충족", "partial": "일부", "none": "부족"}


class RiskItem(BaseModel):
    """리스크 또는 사업 방향 항목. 인용이 최소 1개 있어야 한다."""

    title: str
    description: str
    relevance_to_job: str | None = None
    category: Literal["business", "financial"] = "business"  # 사업위험 / 재무위험(환율·유동성 등)
    citations: list[Citation] = Field(min_length=1)


class RiskAnalysis(BaseModel):
    """사업보고서 기반 분석 결과. 보고서가 없으면 `available=False`와 빈 목록."""

    risks: list[RiskItem] = Field(default_factory=list)
    business_direction: list[RiskItem] = Field(default_factory=list)
    available: bool = True
    report_year: int | None = None


class RemovedSpan(BaseModel):
    """검증 노드가 항목에서 지운 구간(원문 그대로의 부분 문자열)."""

    text: str
    problem: Literal["addition", "widening", "subject_swap", "other"]


class ItemVerification(BaseModel):
    """항목 하나의 검증 기록. `ref`는 `r<순번>`(리스크)·`d<순번>`(사업 방향), 1부터."""

    ref: str
    action: Literal["keep", "trimmed", "dropped"]
    title_before: str
    description_before: str
    removed: list[RemovedSpan] = Field(default_factory=list)
    invalid_spans: int = 0  # 원문에 없어 무시한 삭제 요청 수
    reason: str | None = None


class RiskVerification(BaseModel):
    """근거 검증 노드의 결과 기록. `ran=False`면 검증하지 않았다(꺼짐·보고서 없음·호출 실패)."""

    ran: bool = False
    items: list[ItemVerification] = Field(default_factory=list)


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


class KeyPoint(BaseModel):
    """핵심 요약 한 항목. `basis`는 브리프 안의 근거 ID(company, news:1, risk:2, gap:Python …)."""

    text: str
    basis: list[str] = Field(min_length=1)


class KeyPoints(BaseModel):
    """이 지원에서 꼭 기억할 3가지. 근거가 없거나 데이터가 없는 항목은 None."""

    company: KeyPoint | None = None  # 회사 상황
    fit: KeyPoint | None = None  # 내 강점·약점
    recent_issue: KeyPoint | None = None  # 면접에서 쓸 최근 이슈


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
    risk_verification: RiskVerification = Field(default_factory=RiskVerification)
    gaps: list[GapItem] = Field(default_factory=list)
    fit_summary: str = ""
    key_points: KeyPoints | None = None  # 핵심 요약(모든 노드 완료 후 생성)
    data_availability: dict[str, bool] = Field(
        default_factory=dict
    )  # dart, report, news, experiences
    # 회사 미특정 이유: "not_found"(DART에 없음) | "user_none"(해당 없음 선택) | ""(특정됨/모름)
    company_resolution: str = ""
    errors: dict[str, str] = Field(default_factory=dict)  # 실패한 노드 → 오류 메시지
    timings: dict[str, float] = Field(default_factory=dict)  # 노드별 소요 시간(초)
