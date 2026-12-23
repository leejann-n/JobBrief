"""브리프 그래프의 state와 노드 완료 이벤트."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, Field

from jobbrief.schemas.brief import GapItem, JobBrief, KeyPoints, RiskItem, RiskVerification
from jobbrief.schemas.company import CompanyCandidate, CompanySnapshot
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.news import NewsDigest
from jobbrief.schemas.posting import PostingAnalysis


def merge_dict(left: dict | None, right: dict | None) -> dict:
    """병렬 노드가 각자 쓴 dict(errors, timings)를 합치는 reducer."""
    return {**(left or {}), **(right or {})}


class BriefState(TypedDict, total=False):
    """브리프 그래프의 상태. 노드는 바꾼 키만 반환한다."""

    # 입력
    posting_text: str
    posting_override: (
        PostingAnalysis  # 이미 파싱한 공고(있으면 parse_posting 노드가 LLM을 쓰지 않음)
    )
    corp_code_override: str | None
    # 중간 결과
    posting: PostingAnalysis
    company_candidates: list[CompanyCandidate]
    corp_code: str | None
    company_resolution: str  # "not_found" | "user_none" | "" (JobBrief.company_resolution과 동일)
    company: CompanySnapshot
    news: NewsDigest
    risks: list[RiskItem]
    business_direction: list[RiskItem]
    risk_available: bool
    report_year: int | None
    risk_verification: RiskVerification
    experiences: list[Experience]
    gaps: list[GapItem]
    fit_summary: str
    key_points: KeyPoints | None
    brief: JobBrief
    # 메타
    data_availability: dict[str, bool]
    errors: Annotated[dict[str, str], merge_dict]
    timings: Annotated[dict[str, float], merge_dict]


class BriefEvent(BaseModel):
    """노드 시작/완료/오류 이벤트. UI가 섹션이 끝나는 대로 순차 표시하는 데 쓴다.

    `update`는 완료된 노드가 state에 쓴 값(예: `{"company": CompanySnapshot}`)이다.
    병렬 노드는 서로 다른 스레드에서 호출하므로 콜백은 스레드 안전해야 한다.
    """

    node: str
    status: Literal["start", "done", "error"]
    seconds: float | None = None
    error: str | None = None
    update: dict[str, Any] = Field(default_factory=dict)


EventCallback = Callable[[BriefEvent], None]

# 사용자에게 보이는 노드 이름(진행 표시용)
NODE_LABELS = {
    "parse_posting": "공고 분석",
    "resolve_company": "회사 식별",
    "prepare_company_data": "회사 데이터 준비",
    "company_snapshot": "회사 한눈에 보기",
    "news_digest": "요즘 이 회사는",
    "risk_analysis": "리스크와 사업 방향",
    "verify_risks": "리스크 근거 검증",
    "load_experiences": "경험 DB 불러오기",
    "gap_analysis": "갭 분석",
    "key_summary": "핵심 요약",
    "assemble_brief": "브리프 조립",
    "interpret_questions": "문항 해석",
    "match_materials": "소재 추천",
    "design_outline": "문단 개요",
    "generate_questions": "예상 질문 생성",
}
