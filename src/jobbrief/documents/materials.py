"""소재 추천: 문항별 1·2순위 경험을 배분한다. ID 검증과 1순위 중복 감지는 코드가 한다."""

from __future__ import annotations

import json
import logging
from collections import defaultdict

from pydantic import BaseModel, Field

from jobbrief.documents.context import experiences_json
from jobbrief.llm.client import LLMClient
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.brief import STRENGTH_LABEL, JobBrief
from jobbrief.schemas.documents import (
    MaterialAssignment,
    MaterialPlan,
    NoFitQuestion,
    QuestionInterpretation,
)
from jobbrief.schemas.experience import Experience

logger = logging.getLogger(__name__)

MATERIALS_MAX_TOKENS = 8192
NO_EXPERIENCE_HINT = "등록된 경험이 없습니다. 경험 DB에 경험을 먼저 추가하세요."


class _Response(BaseModel):
    assignments: list[MaterialAssignment] = Field(default_factory=list)
    duplicate_warnings: list[str] = Field(default_factory=list)
    no_fit_questions: list[NoFitQuestion] = Field(default_factory=list)


def _gaps_json(brief: JobBrief) -> str:
    return json.dumps(
        [
            {
                "requirement": g.requirement,
                "strength": STRENGTH_LABEL[g.strength],
                "evidence_experience_ids": g.evidence_experience_ids,
            }
            for g in brief.gaps
        ],
        ensure_ascii=False,
    )


def find_primary_duplicates(assignments: list[MaterialAssignment]) -> dict[str, list[str]]:
    """같은 경험이 2개 이상 문항의 1순위인 경우 {경험 ID: [문항 ID…]}."""
    by_exp: dict[str, list[str]] = defaultdict(list)
    for a in assignments:
        if a.primary is not None:
            by_exp[a.primary.experience_id].append(a.question_id)
    return {exp: qs for exp, qs in by_exp.items() if len(qs) > 1}


def _retry_note(duplicates: dict[str, list[str]]) -> str:
    lines = [f"- {exp}: {', '.join(qs)}" for exp, qs in duplicates.items()]
    return (
        "\n\n[추가 지시] 아래 경험이 둘 이상의 문항에서 1순위로 배정되었습니다. "
        "문항마다 서로 다른 경험이 1순위가 되도록 재배분하세요(해당 문항에서 같은 경험을 꼭 써야 "
        "한다면 duplicate_warnings에 이유를 적고 강조할 측면을 다르게 하세요).\n" + "\n".join(lines)
    )


def _ask(
    llm: LLMClient,
    interpretations: list[QuestionInterpretation],
    experiences: list[Experience],
    brief: JobBrief,
    note: str = "",
) -> _Response:
    prompt = load_prompt(
        "documents/material_matcher.md",
        interpretations_json=json.dumps(
            [i.model_dump() for i in interpretations], ensure_ascii=False
        ),
        experiences_json=experiences_json(experiences),
        gaps_json=_gaps_json(brief),
    )
    return llm.complete_json(
        prompt.system, prompt.user + note, _Response, max_tokens=MATERIALS_MAX_TOKENS
    )


def _validate(
    response: _Response, question_ids: list[str], valid_ids: set[str]
) -> tuple[list[MaterialAssignment], list[NoFitQuestion]]:
    """경험 ID 검증: 없는 ID는 제거, 1순위가 무효이면 2순위 승격, 둘 다 없으면 no_fit."""
    wanted = set(question_ids)
    no_fit = {n.question_id: n for n in response.no_fit_questions if n.question_id in wanted}
    assigned: dict[str, MaterialAssignment] = {}
    for a in response.assignments:
        if a.question_id not in wanted or a.question_id in assigned:
            logger.warning("입력에 없거나 중복된 문항 배분을 버립니다: %r", a.question_id)
            continue
        choices = []
        for choice in (a.primary, a.secondary):
            if choice is None:
                continue
            if choice.experience_id not in valid_ids:
                logger.warning(
                    "존재하지 않는 경험 ID 제거: %r (%s)", choice.experience_id, a.question_id
                )
            elif all(c.experience_id != choice.experience_id for c in choices):
                choices.append(choice)
        if choices:
            assigned[a.question_id] = MaterialAssignment(
                question_id=a.question_id,
                primary=choices[0],
                secondary=choices[1] if len(choices) > 1 else None,
            )
    for qid in question_ids:
        if qid in assigned:
            no_fit.pop(qid, None)
        elif qid not in no_fit:
            logger.warning("문항 %s에 유효한 소재가 없어 '쓸 만한 경험 없음'으로 표시합니다", qid)
            no_fit[qid] = NoFitQuestion(question_id=qid)
    ordered = [assigned[q] for q in question_ids if q in assigned]
    return ordered, [no_fit[q] for q in question_ids if q in no_fit]


def plan_materials(
    interpretations: list[QuestionInterpretation],
    experiences: list[Experience],
    brief: JobBrief,
    *,
    llm: LLMClient,
) -> MaterialPlan:
    """문항별 소재를 배분한다(LLM 1회, 1순위 중복 시 +1).

    - 경험 DB가 비어 있으면 LLM 없이 전 문항 `no_fit`.
    - 같은 경험이 여러 문항의 1순위면 중복 문항 목록과 함께 1회 재배분을 요청하고,
      그래도 남으면 코드가 `duplicate_warnings`에 경고를 추가한다.
    """
    question_ids = [i.question_id for i in interpretations]
    if not experiences:
        logger.warning("경험 DB가 비어 있어 모든 문항을 '쓸 만한 경험 없음'으로 둡니다")
        return MaterialPlan(
            no_fit_questions=[
                NoFitQuestion(question_id=q, hint=NO_EXPERIENCE_HINT) for q in question_ids
            ]
        )

    valid_ids = {e.id for e in experiences}
    response = _ask(llm, interpretations, experiences, brief)
    assignments, no_fit = _validate(response, question_ids, valid_ids)
    warnings = list(response.duplicate_warnings)

    duplicates = find_primary_duplicates(assignments)
    if duplicates:
        logger.warning("1순위 경험이 중복되어 재배분을 요청합니다: %s", duplicates)
        retry = _ask(llm, interpretations, experiences, brief, _retry_note(duplicates))
        assignments, no_fit = _validate(retry, question_ids, valid_ids)
        warnings = list(retry.duplicate_warnings)
        for exp_id, qs in find_primary_duplicates(assignments).items():
            note = (
                f"경험 {exp_id}이(가) {', '.join(qs)}의 1순위로 중복 배정되었습니다. "
                "문항마다 강조할 측면을 다르게 쓰세요."
            )
            if note not in warnings:
                warnings.append(note)
    return MaterialPlan(
        assignments=assignments, duplicate_warnings=warnings, no_fit_questions=no_fit
    )
