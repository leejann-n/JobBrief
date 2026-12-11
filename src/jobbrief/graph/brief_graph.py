"""브리프 그래프의 연결.

공고 파싱 → 회사 식별 → 데이터 준비 → [스냅샷·뉴스·리스크] 병렬 → 경험 → 갭 → 핵심 요약 → 조립.

노드 구현은 `nodes.py`, 이 파일은 노드를 잇는 그래프 정의와 실행 헬퍼(`run_brief`)만 둔다.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Callable
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from pydantic import BaseModel

from jobbrief.graph.deps import BriefDeps
from jobbrief.graph.nodes import NO_COMPANY, build_nodes, make_brief_id
from jobbrief.graph.render import render_markdown
from jobbrief.graph.state import BriefState
from jobbrief.schemas.brief import JobBrief

PARALLEL_NODES = ("company_snapshot", "news_digest", "risk_analysis")


class CompanySelectionRequired(Exception):
    """회사 후보가 여러 개인데 선택 방법(choose)이 없을 때."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        names = [f"{c['corp_code']} {c['corp_name']}" for c in payload.get("candidates", [])]
        super().__init__(f"회사 후보가 여러 개입니다. --corp-code로 지정하세요: {names}")


def default_checkpointer() -> InMemorySaver:
    """schemas의 Pydantic 모델을 허용 목록에 등록한 메모리 체크포인터."""
    from jobbrief.schemas import brief, company, experience, news, posting

    allowed = [
        (module.__name__, cls.__name__)
        for module in (posting, company, news, experience, brief)
        for _, cls in inspect.getmembers(module, inspect.isclass)
        if issubclass(cls, BaseModel) and cls.__module__ == module.__name__
    ]
    return InMemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=allowed))


def make_brief_graph(deps: BriefDeps, checkpointer: Any | None = None):
    """의존성을 주입해 컴파일된 브리프 그래프를 만든다(노드 구현은 `nodes.build_nodes`)."""
    graph = StateGraph(BriefState)
    for name, fn in build_nodes(deps).items():
        graph.add_node(name, fn)

    graph.add_edge(START, "parse_posting")
    graph.add_edge("parse_posting", "resolve_company")
    graph.add_edge("resolve_company", "prepare_company_data")
    for name in PARALLEL_NODES:
        graph.add_edge("prepare_company_data", name)
    graph.add_edge(list(PARALLEL_NODES), "load_experiences")
    graph.add_edge("load_experiences", "gap_analysis")
    graph.add_edge("gap_analysis", "key_summary")
    graph.add_edge("key_summary", "assemble_brief")
    graph.add_edge("assemble_brief", END)
    return graph.compile(checkpointer=checkpointer or default_checkpointer())


def run_brief(
    graph: Any,
    *,
    posting_text: str | None = None,
    posting: Any | None = None,
    corp_code_override: str | None = None,
    choose: Callable[[dict[str, Any]], str | None] | None = None,
    thread_id: str | None = None,
) -> JobBrief:
    """그래프를 끝까지 실행한다. 회사 후보 interrupt가 나면 `choose(payload)`의 답으로 재개한다.

    `choose`가 corp_code 또는 None(해당 없음)을 돌려준다. `choose`가 없으면
    `CompanySelectionRequired`를 낸다.
    """
    if posting_text is None and posting is None:
        raise ValueError("posting_text 또는 posting이 필요합니다")
    config = {"configurable": {"thread_id": thread_id or uuid.uuid4().hex}}
    payload: dict[str, Any] = {"corp_code_override": corp_code_override}
    if posting is not None:
        payload["posting_override"] = posting
    else:
        payload["posting_text"] = posting_text
    result = graph.invoke(payload, config)
    while result.get("__interrupt__"):
        request = result["__interrupt__"][0].value
        if choose is None:
            raise CompanySelectionRequired(request)
        answer = choose(request)
        result = graph.invoke(Command(resume=answer if answer else NO_COMPANY), config)
    return result["brief"]


__all__ = [
    "CompanySelectionRequired",
    "make_brief_graph",
    "make_brief_id",
    "render_markdown",
    "run_brief",
]
