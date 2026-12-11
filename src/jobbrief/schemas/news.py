"""뉴스·공시 스키마. 뉴스는 API가 주는 메타데이터 5개 필드만 가진다(원문 저장 금지)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from jobbrief.schemas.citation import Citation

DART_VIEWER_URL = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}"


class NewsItem(BaseModel):
    """네이버 뉴스 검색 결과 한 건. 이 외 필드는 저장하지 않는다(extra 금지)."""

    model_config = ConfigDict(extra="forbid")

    title: str
    description: str
    link: str
    originallink: str
    pub_date: datetime

    @property
    def url(self) -> str:
        """인용 링크: 원문 매체 URL(originallink), 비어 있으면 네이버 링크."""
        return self.originallink or self.link


class CleanedNews(BaseModel):
    """정제를 마친 기사. `dup_count`는 같은 사건으로 묶인 기사 수(중요도 신호)."""

    item: NewsItem
    dup_count: int = 1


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
    """주제별 요약. 근거(citations)가 최소 1개 있어야 한다."""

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
    """ "요즘 이 회사는" 결과: 주제 목록과 실제로 확보한 뉴스 기간.

    UI에서 "최근 N일 뉴스 기준"으로 표시할 수 있도록 `covered_days`를 제공한다.
    뉴스가 없으면 `news_from`/`news_to`는 None.
    """

    topics: list[NewsTopic] = Field(default_factory=list)
    requested_days: int
    news_from: date | None = None
    news_to: date | None = None
    news_count: int = 0

    @property
    def covered_days(self) -> int | None:
        """가장 오래된 기사부터 최신 기사까지의 일수(포함, 최소 1). 기사가 없으면 None."""
        if self.news_from is None or self.news_to is None:
            return None
        return (self.news_to - self.news_from).days + 1
