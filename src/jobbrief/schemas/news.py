"""공시 목록과 뉴스 검색 결과 스키마.

`NewsItem`은 뉴스 검색 탭이 화면에 그리기만 하는 값이다(저장·AI 입력 금지). 브리프에 저장되는
"요즘 이 회사는"(`NewsDigest`)은 DART 공시 목록이다.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from jobbrief.schemas.citation import Citation

DART_VIEWER_URL = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}"


class NewsItem(BaseModel):
    """네이버 뉴스 검색 결과 한 건. API가 준 문자열을 바꾸지 않고 그대로 담는다."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    title: str = ""
    description: str = ""
    link: str = ""
    originallink: str = ""
    pub_date: str = Field(default="", alias="pubDate")


Priority = Literal["high", "normal", "low"]


class DisclosureItem(BaseModel):
    """DART 공시 한 건(제목·접수번호 등 메타데이터만)."""

    rcept_no: str
    report_nm: str
    rcept_date: date
    filer: str = ""
    priority: Priority = "normal"

    @property
    def url(self) -> str:
        """DART 뷰어 URL."""
        return DART_VIEWER_URL.format(rcept_no=self.rcept_no)


TopicCategory = Literal["business", "finance", "people_org", "risk_issue", "esg", "other"]


class NewsTopic(BaseModel):
    """예전 브리프의 주제별 요약(읽기 전용 호환). 근거(citations)가 최소 1개 있어야 한다."""

    category: TopicCategory
    headline: str
    summary: str
    citations: list[Citation] = Field(min_length=1)

    @model_validator(mode="after")
    def _non_empty_text(self) -> NewsTopic:
        if not self.headline.strip() or not self.summary.strip():
            raise ValueError("headline/summary가 비어 있습니다")
        return self


class NewsDigest(BaseModel):
    """ "요즘 이 회사는" 결과: 최근 DART 공시 목록.

    `topics`는 예전에 저장한 브리프를 읽기 위한 것이며 새 브리프에서는 비어 있다.
    필드 이름(`JobBrief.news`)은 저장 파일 호환을 위해 그대로 둔다.
    """

    disclosures: list[DisclosureItem] = Field(default_factory=list)
    topics: list[NewsTopic] = Field(default_factory=list)
    requested_days: int
