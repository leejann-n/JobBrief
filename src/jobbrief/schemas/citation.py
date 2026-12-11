"""출처(인용) 스키마. docs/ARCHITECTURE.md §3 정의를 따른다."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class Citation(BaseModel):
    """분석 결과의 근거 출처 하나."""

    source_type: Literal["business_report", "disclosure", "news"]
    title: str  # 섹션명 / 공시명 / 기사 제목
    ref: str  # chunk_id / 접수번호(rcept_no) / URL
    date: str | None = None
    snippet: str | None = None  # 사업보고서 청크 일부(최대 200자). 뉴스는 API description만
