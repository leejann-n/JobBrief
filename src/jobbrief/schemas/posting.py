"""채용 공고 분석 스키마."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Requirement(BaseModel):
    """공고의 요구 역량 한 개."""

    name: str
    category: Literal["hard_skill", "soft_skill", "domain", "certificate", "experience"]
    required: bool  # 필수 / 우대
    evidence_text: str  # 공고 원문 근거 구절


class EssayQuestion(BaseModel):
    """자기소개서 문항."""

    id: str
    text: str
    char_limit: int | None = None


class PostingAnalysis(BaseModel):
    """공고 구조화 결과. 리스트 필드는 필수(잘린 JSON이 빈 결과로 통과하는 것을 막는다)."""

    company_name: str
    job_title: str
    responsibilities: list[str]
    requirements: list[Requirement]
    essay_questions: list[EssayQuestion]
    deadline: str | None = None
    keywords: list[str] = Field(default_factory=list)
