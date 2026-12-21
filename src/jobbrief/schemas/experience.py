"""이력서 경험 스키마."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ExperienceType = Literal[
    "project", "internship", "work", "activity", "education", "certificate", "award", "other"
]


class ExtractedExperience(BaseModel):
    """LLM이 추출한 경험(id 없음). id는 코드(ExperienceStore)가 부여한다."""

    title: str
    type: ExperienceType = "other"
    period: str | None = None
    role: str | None = None
    situation: str | None = None
    actions: list[str] = Field(default_factory=list)
    results: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    source_excerpt: str | None = None  # 근거가 된 이력서 원문 일부(검증용)


class Experience(ExtractedExperience):
    """경험 DB의 한 항목. `id`는 한 번 부여되면 바뀌지 않는다."""

    id: str
