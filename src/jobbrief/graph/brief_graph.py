"""브리프 그래프의 연결.

공고 파싱 → 회사 식별 → 데이터 준비 → [공시 가지 ∥ 갭 가지] → 핵심 요약 → 조립.

- 공시 가지: `news_digest`("요즘 이 회사는" 공시 목록. 이름은 저장 파일 호환을 위해 유지)
- 갭 가지: [스냅샷 ∥ 리스크 ∥ 경험 불러오기] → 갭. 갭은 공시 목록을 쓰지 않는다.

LangGraph는 같은 단계의 노드가 모두 끝나야 다음 단계로 넘어가므로, 엣지만 조정해서는 갭이 공시
조회를 기다린다. 그래서 두 가지를 각각 하위 그래프로 만들어 부모 그래프의 같은 단계에서 병렬로
돌린다. 하위 그래프 안에서는 단계가 독립이라 갭이 스냅샷·리스크 직후에 시작한다.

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
NEWS_BRANCH = "news_branch"
GAP_BRANCH = "gap_branch"
# 가지가 부모 상태에 돌려주는 키. 가지가 읽기만 한 키(posting 등)를 돌려주면 두 가지가 같은 키를
# 한 단계에서 쓰게 되어 충돌하므로, 만든 값만 돌려준다.
_NEWS_OUT = ("news", "errors", "timings")
_GAP_OUT = (
    "company",
    "risks",
    "business_direction",
    "risk_available",
    "report_year",
    "risk_verification",
    "experiences",
    "gaps",
    "fit_summary",
    "errors",
    "timings",
)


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
    nodes = build_nodes(deps)
    news_branch = _news_branch(nodes)
    gap_branch = _gap_branch(nodes)

    graph = StateGraph(BriefState)
    for name in ("parse_posting", "resolve_company", "prepare_company_data"):
        graph.add_node(name, nodes[name])
    graph.add_node(NEWS_BRANCH, _branch_runner(news_branch, _NEWS_OUT))
    graph.add_node(GAP_BRANCH, _branch_runner(gap_branch, _GAP_OUT))
    graph.add_node("key_summary", nodes["key_summary"])
    graph.add_node("assemble_brief", nodes["assemble_brief"])

    graph.add_edge(START, "parse_posting")
    graph.add_edge("parse_posting", "resolve_company")
    graph.add_edge("resolve_company", "prepare_company_data")
    graph.add_edge("prepare_company_data", NEWS_BRANCH)
    graph.add_edge("prepare_company_data", GAP_BRANCH)
    graph.add_edge([NEWS_BRANCH, GAP_BRANCH], "key_summary")
    graph.add_edge("key_summary", "assemble_brief")
    graph.add_edge("assemble_brief", END)
    return graph.compile(checkpointer=checkpointer or default_checkpointer())


def _news_branch(nodes: dict[str, Any]) -> Any:
    """공시 가지: `news_digest` 하나."""
    branch = StateGraph(BriefState)
    branch.add_node("news_digest", nodes["news_digest"])
    branch.add_edge(START, "news_digest")
    branch.add_edge("news_digest", END)
    return branch.compile(checkpointer=False)


def _gap_branch(nodes: dict[str, Any]) -> Any:
    """갭 가지: [스냅샷 ∥ 리스크→근거 검증 ∥ 경험 불러오기] 모두 끝나면 갭(공시 목록은 안 기다림).

    근거 검증(`verify_risks`)은 꺼져 있으면 아무것도 하지 않고 통과한다(기본 꺼짐).
    """
    prerequisites = ("company_snapshot", "verify_risks", "load_experiences")
    branch = StateGraph(BriefState)
    for name in ("risk_analysis", *prerequisites, "gap_analysis"):
        branch.add_node(name, nodes[name])
    for name in ("company_snapshot", "risk_analysis", "load_experiences"):
        branch.add_edge(START, name)
    branch.add_edge("risk_analysis", "verify_risks")
    branch.add_edge(list(prerequisites), "gap_analysis")
    branch.add_edge("gap_analysis", END)
    return branch.compile(checkpointer=False)


def _branch_runner(branch: Any, keys: tuple[str, ...]) -> Callable[[BriefState], dict[str, Any]]:
    """하위 그래프를 부모의 노드 하나로 실행하고 가지가 만든 키만 돌려준다."""

    def run(state: BriefState) -> dict[str, Any]:
        result = branch.invoke(state)
        return {key: result[key] for key in keys if key in result}

    return run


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


class BriefStep(BaseModel):
    """그래프를 한 번 돌린 결과: 끝났으면 `brief`, 회사 후보 선택이 필요하면 `request`."""

    thread_id: str
    brief: JobBrief | None = None
    request: dict[str, Any] | None = None


def _step(result: dict[str, Any], thread_id: str) -> BriefStep:
    if result.get("__interrupt__"):
        return BriefStep(thread_id=thread_id, request=result["__interrupt__"][0].value)
    return BriefStep(thread_id=thread_id, brief=result["brief"])


def start_brief(
    graph: Any,
    *,
    posting_text: str | None = None,
    posting: Any | None = None,
    corp_code_override: str | None = None,
    thread_id: str | None = None,
) -> BriefStep:
    """그래프를 끝나거나 회사 후보 interrupt에서 멈출 때까지 돌린다(UI용, 블로킹 콜백 없음)."""
    if posting_text is None and posting is None:
        raise ValueError("posting_text 또는 posting이 필요합니다")
    tid = thread_id or uuid.uuid4().hex
    payload: dict[str, Any] = {"corp_code_override": corp_code_override}
    if posting is not None:
        payload["posting_override"] = posting
    else:
        payload["posting_text"] = posting_text
    return _step(graph.invoke(payload, {"configurable": {"thread_id": tid}}), tid)


def resume_brief(graph: Any, thread_id: str, corp_code: str | None) -> BriefStep:
    """interrupt에서 멈춘 그래프를 후보 선택으로 재개한다. `corp_code`가 None이면 해당 없음."""
    command = Command(resume=corp_code if corp_code else NO_COMPANY)
    result = graph.invoke(command, {"configurable": {"thread_id": thread_id}})
    return _step(result, thread_id)


__all__ = [
    "BriefStep",
    "CompanySelectionRequired",
    "make_brief_graph",
    "make_brief_id",
    "render_markdown",
    "resume_brief",
    "run_brief",
    "start_brief",
]
