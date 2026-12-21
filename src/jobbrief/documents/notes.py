"""문항 하나의 각주 번호(해설 → 소재 → 회사 연결 순). 2면 화면과 마크다운이 같이 쓴다."""

from __future__ import annotations

from dataclasses import dataclass, field

from jobbrief.graph.footnotes import (
    BriefContent,
    Footnotes,
    experience_note,
    question_note,
    title_sources,
)
from jobbrief.schemas.documents import CompanyHook, DocumentsResult, MaterialChoice


@dataclass
class QuestionNotes:
    """자리별 각주 번호. 출처를 못 찾는 회사 연결 포인트는 `hooks`에 넣지 않는다."""

    intent: list[int] = field(default_factory=list)
    materials: list[tuple[str, MaterialChoice, list[int]]] = field(default_factory=list)
    hooks: list[tuple[CompanyHook, list[int]]] = field(default_factory=list)


def question_notes(
    brief: BriefContent,
    result: DocumentsResult,
    question_id: str,
    notes: Footnotes,
    *,
    from_posting: bool,
) -> QuestionNotes:
    """문항의 각주를 `notes`에 등록한다. 소재는 (추천·보조, 선택, 번호)."""
    out = QuestionNotes()
    interp = next((i for i in result.interpretations if i.question_id == question_id), None)
    if interp is not None:
        out.intent = notes.add([question_note(question_id, from_posting=from_posting)])
    assigned = result.material_plan.assignments
    if (a := next((a for a in assigned if a.question_id == question_id), None)) is not None:
        for rank, choice in (("추천", a.primary), ("보조", a.secondary)):
            if choice is not None:
                numbers = notes.add([experience_note(choice.experience_id)])
                out.materials.append((rank, choice, numbers))
    for hook in interp.company_hooks if interp else []:
        if sources := title_sources(brief, hook.source_title):
            out.hooks.append((hook, notes.add(sources)))
    return out
