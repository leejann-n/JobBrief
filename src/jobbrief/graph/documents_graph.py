"""서류 준비 그래프: 문항 해석 → 소재 추천 → 개요 설계. 첨삭은 초안이 생긴 뒤 별도로 호출한다.

- 문항 해석이 실패하면 뒤 단계를 할 수 없어 그래프가 멈춘다(핵심 노드).
- 소재 추천이 실패하면 빈 계획으로 계속하고, 개요는 문항마다 따로 실패를 기록한다.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from jobbrief.documents.interpret import interpret_questions, resolve_questions
from jobbrief.documents.materials import plan_materials
from jobbrief.documents.outline import design_outline
from jobbrief.graph.state import BriefEvent, EventCallback, merge_dict
from jobbrief.llm.client import LLMClient
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.documents import (
    DocumentsResult,
    MaterialPlan,
    Outline,
    QuestionInterpretation,
)
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.posting import EssayQuestion

logger = logging.getLogger(__name__)

NodeFn = Callable[["DocumentsState"], dict[str, Any]]


class DocumentsState(TypedDict, total=False):
    """서류 그래프의 상태. 노드는 바꾼 키만 반환한다."""

    brief: JobBrief
    experiences: list[Experience]
    questions: list[EssayQuestion]
    interpretations: list[QuestionInterpretation]
    material_plan: MaterialPlan
    outlines: list[Outline]
    errors: Annotated[dict[str, str], merge_dict]
    timings: Annotated[dict[str, float], merge_dict]


@dataclass
class DocumentsDeps:
    """서류 그래프의 의존성."""

    llm: LLMClient
    on_event: EventCallback | None = None


def build_document_nodes(deps: DocumentsDeps) -> dict[str, NodeFn]:
    """의존성을 주입한 노드 함수들(이벤트·시간 기록·부분 실패 처리 포함)."""

    def emit(event: BriefEvent) -> None:
        if deps.on_event is None:
            return
        try:
            deps.on_event(event)
        except Exception:  # UI 콜백 오류가 분석을 깨뜨리면 안 된다
            logger.exception("이벤트 콜백 오류(무시)")

    def node(name: str, fn: NodeFn, *, critical: bool = False, fallback: NodeFn | None = None):
        def run(state: DocumentsState) -> dict[str, Any]:
            emit(BriefEvent(node=name, status="start"))
            started = time.perf_counter()
            error: str | None = None
            try:
                update = fn(state)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                if critical or fallback is None:
                    emit(
                        BriefEvent(
                            node=name,
                            status="error",
                            seconds=round(time.perf_counter() - started, 2),
                            error=error,
                        )
                    )
                    raise
                logger.exception("노드 실패(계속 진행): %s", name)
                update = {**fallback(state), "errors": {name: error}}
            seconds = round(time.perf_counter() - started, 2)
            emit(
                BriefEvent(
                    node=name,
                    status="error" if error else "done",
                    seconds=seconds,
                    error=error,
                    update=dict(update),
                )
            )
            return {**update, "timings": {name: seconds}}

        return run

    def interpret_node(state: DocumentsState) -> dict[str, Any]:
        questions = resolve_questions(state["brief"], state.get("questions"))
        interpretations = interpret_questions(state["brief"], llm=deps.llm, questions=questions)
        return {"questions": questions, "interpretations": interpretations}

    def materials_node(state: DocumentsState) -> dict[str, Any]:
        plan = plan_materials(
            state["interpretations"], state.get("experiences", []), state["brief"], llm=deps.llm
        )
        return {"material_plan": plan}

    def outline_node(state: DocumentsState) -> dict[str, Any]:
        interp = {i.question_id: i for i in state["interpretations"]}
        by_id = {e.id: e for e in state.get("experiences", [])}
        plan = state.get("material_plan") or MaterialPlan()
        assigned = {a.question_id: a for a in plan.assignments}
        outlines: list[Outline] = []
        errors: dict[str, str] = {}
        for q in state["questions"]:
            a = assigned.get(q.id)
            chosen = [
                by_id[c.experience_id]
                for c in ((a.primary, a.secondary) if a else ())
                if c is not None and c.experience_id in by_id
            ]
            try:
                outlines.append(
                    design_outline(q, interp[q.id], chosen, state["brief"], llm=deps.llm)
                )
            except Exception as exc:  # 한 문항의 실패가 나머지를 막지 않는다
                logger.exception("개요 설계 실패(계속 진행): %s", q.id)
                errors[f"outline:{q.id}"] = f"{type(exc).__name__}: {exc}"
        return {"outlines": outlines, "errors": errors}

    return {
        "interpret_questions": node("interpret_questions", interpret_node, critical=True),
        "match_materials": node(
            "match_materials", materials_node, fallback=lambda s: {"material_plan": MaterialPlan()}
        ),
        "design_outline": node("design_outline", outline_node, fallback=lambda s: {"outlines": []}),
    }


def make_documents_graph(deps: DocumentsDeps):
    """컴파일된 서류 그래프. interrupt가 없어 체크포인터를 쓰지 않는다."""
    graph = StateGraph(DocumentsState)
    for name, fn in build_document_nodes(deps).items():
        graph.add_node(name, fn)
    graph.add_edge(START, "interpret_questions")
    graph.add_edge("interpret_questions", "match_materials")
    graph.add_edge("match_materials", "design_outline")
    graph.add_edge("design_outline", END)
    return graph.compile()


def run_documents(
    graph: Any,
    brief: JobBrief,
    experiences: list[Experience],
    questions: list[EssayQuestion] | None = None,
) -> DocumentsResult:
    """그래프를 실행해 `DocumentsResult`를 돌려준다. 공고에 문항이 없으면 `questions`로 준다."""
    state = graph.invoke({"brief": brief, "experiences": experiences, "questions": questions or []})
    return DocumentsResult(
        brief_id=brief.id,
        interpretations=state.get("interpretations", []),
        material_plan=state.get("material_plan") or MaterialPlan(),
        outlines=state.get("outlines", []),
        errors=dict(state.get("errors", {})),
    )
