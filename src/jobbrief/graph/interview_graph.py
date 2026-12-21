"""면접 그래프: 예상 질문 생성. 답변 피드백·모의 면접은 사용자 입력이 필요해 따로 호출한다.

질문 생성이 핵심 노드이므로 실패하면 그래프가 멈춘다.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph

from jobbrief.graph.state import BriefEvent, EventCallback, merge_dict
from jobbrief.interview.questions import generate_questions
from jobbrief.llm.client import LLMClient
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import InterviewResult, QuestionSet

logger = logging.getLogger(__name__)

NODE = "generate_questions"


class InterviewState(TypedDict, total=False):
    """면접 그래프의 상태."""

    brief: JobBrief
    experiences: list[Experience]
    essays: dict[str, str]
    n_per_category: int
    question_set: QuestionSet
    errors: Annotated[dict[str, str], merge_dict]
    timings: Annotated[dict[str, float], merge_dict]


@dataclass
class InterviewDeps:
    """면접 그래프의 의존성."""

    llm: LLMClient
    on_event: EventCallback | None = None


def _emit(deps: InterviewDeps, event: BriefEvent) -> None:
    if deps.on_event is None:
        return
    try:
        deps.on_event(event)
    except Exception:  # UI 콜백 오류가 생성을 깨뜨리면 안 된다
        logger.exception("이벤트 콜백 오류(무시)")


def make_interview_graph(deps: InterviewDeps):
    """컴파일된 면접 그래프(노드 1개)."""

    def generate_node(state: InterviewState) -> dict[str, Any]:
        _emit(deps, BriefEvent(node=NODE, status="start"))
        started = time.perf_counter()
        try:
            question_set = generate_questions(
                state["brief"],
                state.get("experiences", []),
                state.get("essays"),
                state.get("n_per_category", 3),
                llm=deps.llm,
            )
        except Exception as exc:
            _emit(
                deps,
                BriefEvent(
                    node=NODE,
                    status="error",
                    seconds=round(time.perf_counter() - started, 2),
                    error=f"{type(exc).__name__}: {exc}",
                ),
            )
            raise
        seconds = round(time.perf_counter() - started, 2)
        update = {"question_set": question_set}
        _emit(deps, BriefEvent(node=NODE, status="done", seconds=seconds, update=dict(update)))
        return {**update, "timings": {NODE: seconds}}

    graph = StateGraph(InterviewState)
    graph.add_node(NODE, generate_node)
    graph.add_edge(START, NODE)
    graph.add_edge(NODE, END)
    return graph.compile()


def run_interview(
    graph: Any,
    brief: JobBrief,
    experiences: list[Experience],
    essays: dict[str, str] | None = None,
    n_per_category: int = 3,
) -> InterviewResult:
    """그래프를 실행해 `InterviewResult`를 돌려준다."""
    state = graph.invoke(
        {
            "brief": brief,
            "experiences": experiences,
            "essays": essays or {},
            "n_per_category": n_per_category,
        }
    )
    question_set: QuestionSet = state["question_set"]
    return InterviewResult(
        brief_id=brief.id,
        set_id=uuid4().hex[:12],
        questions=question_set.questions,
        notes=question_set.notes,
        errors=dict(state.get("errors", {})),
    )
