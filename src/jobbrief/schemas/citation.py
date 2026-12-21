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


class SourceNote(BaseModel):
    """각주 하나. `key`가 같으면 같은 번호를 쓴다."""

    key: str
    label: str
    url: str | None = None
    chunk: str | None = None  # 사업보고서 청크 위치(섹션-청크). 화면의 출처 목록에만 쓴다
