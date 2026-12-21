"""브리프 그래프를 백그라운드 스레드로 돌리고, 노드 이벤트를 큐로 UI에 전달한다(위젯 없음).

Streamlit 위젯은 스크립트 스레드에서만 안전하게 갱신할 수 있다. 병렬 노드가 다른 스레드에서
`on_event`를 부르므로, 콜백은 큐에 넣기만 하고 화면은 메인 스크립트가 큐를 비우며 그린다.
"""

from __future__ import annotations

import dataclasses
import logging
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from jobbrief.graph.brief_graph import BriefStep, make_brief_graph, resume_brief, start_brief
from jobbrief.graph.deps import BriefDeps
from jobbrief.graph.state import BriefEvent
from jobbrief.schemas.brief import GapItem, JobBrief, KeyPoints, RiskItem
from jobbrief.schemas.company import CompanySnapshot
from jobbrief.schemas.news import NewsDigest
from jobbrief.schemas.posting import PostingAnalysis

logger = logging.getLogger(__name__)

# 섹션 → 그 섹션을 채우는 노드
SECTION_NODES = {
    "key": "key_summary",
    "company": "company_snapshot",
    "news": "news_digest",
    "risks": "risk_analysis",
    "gap": "gap_analysis",
}
PREPARE_NODE = "prepare_company_data"
PREPARE_NOTICE_SECONDS = 5.0  # 이보다 빨리 끝나면 "이미 준비된 회사"로 본다
FRIENDLY_ERROR = "브리프를 만드는 중 문제가 생겼습니다. 잠시 후 다시 시도해 주세요."


@dataclass
class BriefView:
    """화면이 그리는 브리프 내용. 실행 중에는 일부만 채워져 있고, `done`이 끝난 노드다."""

    posting: PostingAnalysis | None = None
    corp_code: str | None = None
    company_resolution: str = ""  # "not_found" | "user_none" | ""
    company: CompanySnapshot | None = None
    news: NewsDigest | None = None
    risks: list[RiskItem] = field(default_factory=list)
    business_direction: list[RiskItem] = field(default_factory=list)
    risk_available: bool = False
    report_year: int | None = None
    experiences_loaded: bool = False
    gaps: list[GapItem] = field(default_factory=list)
    fit_summary: str = ""
    key_points: KeyPoints | None = None
    summary_predates: bool = False  # 핵심 요약이 생기기 전에 저장한 브리프
    errors: dict[str, str] = field(default_factory=dict)
    done: set[str] = field(default_factory=set)
    failed: bool = False  # 그래프 실행이 실패했다. 안 끝난 섹션은 "진행 중"이 아니다

    @property
    def data_availability(self) -> dict[str, bool]:
        """브리프의 `data_availability`와 같은 의미."""
        return {
            "dart": self.corp_code is not None,
            "report": self.risk_available,
            "news": bool(self.news and (self.news.disclosures or self.news.topics)),
            "experiences": self.experiences_loaded,
        }

    def ready(self, section: str) -> bool:
        """섹션을 채우는 노드가 끝났는지(성공·실패 모두)."""
        return SECTION_NODES[section] in self.done


_VIEW_FIELDS = {f.name for f in dataclasses.fields(BriefView)}


def view_from_brief(brief: JobBrief) -> BriefView:
    """저장된/완성된 브리프를 화면용 뷰로(모든 섹션 완료)."""
    return BriefView(
        posting=brief.posting,
        corp_code=brief.company.corp_code if brief.data_availability.get("dart") else None,
        company_resolution=brief.company_resolution,
        company=brief.company,
        news=brief.news,
        risks=brief.risks,
        business_direction=brief.business_direction,
        risk_available=brief.data_availability.get("report", False),
        report_year=brief.report_year,
        experiences_loaded=brief.data_availability.get("experiences", False),
        gaps=brief.gaps,
        fit_summary=brief.fit_summary,
        key_points=brief.key_points,
        # 옛 파일에는 칸 자체가 없다(새 파일은 비어 있어도 null로 저장)
        summary_predates="key_points" not in brief.model_fields_set,
        errors=dict(brief.errors),
        done=set(SECTION_NODES.values()),
    )


class _Sink:
    """`BriefDeps.on_event`에 꽂는 큐 어댑터."""

    def __init__(self) -> None:
        self.events: queue.Queue[BriefEvent] = queue.Queue()

    def __call__(self, event: BriefEvent) -> None:
        self.events.put(event)


@dataclass
class BriefRun:
    """브리프 한 번의 실행 상태. `st.session_state`에 보관해 rerun 사이에 유지한다."""

    graph: Any
    sink: _Sink
    view: BriefView = field(default_factory=BriefView)
    statuses: dict[str, str] = field(default_factory=dict)  # 노드 → start|done|error
    seconds: dict[str, float] = field(default_factory=dict)
    thread: threading.Thread | None = None
    thread_id: str | None = None
    step: BriefStep | None = None
    failure: str | None = None
    finished: bool = False

    @property
    def running(self) -> bool:
        """스레드가 아직 도는 중인지."""
        return not self.finished

    @property
    def preparing(self) -> bool:
        """회사 데이터 준비 노드가 진행 중인지."""
        return self.statuses.get(PREPARE_NODE) == "start"

    @property
    def prepare_was_fast(self) -> bool:
        """준비 노드가 끝났고 거의 시간이 걸리지 않았는지(이미 적재된 회사)."""
        sec = self.seconds.get(PREPARE_NODE)
        return sec is not None and sec < PREPARE_NOTICE_SECONDS

    def drain(self) -> bool:
        """큐의 이벤트를 모두 반영한다. 반영한 이벤트가 있으면 True."""
        changed = False
        while True:
            try:
                event = self.sink.events.get_nowait()
            except queue.Empty:
                return changed
            changed = True
            self.apply(event)

    def apply(self, event: BriefEvent) -> None:
        """이벤트 하나를 뷰와 진행 상태에 반영한다."""
        self.statuses[event.node] = event.status
        if event.seconds is not None:
            self.seconds[event.node] = event.seconds
        if event.status == "start":
            return
        self.view.done.add(event.node)
        update = event.update
        if "errors" in update:
            self.view.errors.update(update["errors"])
        if event.error:
            self.view.errors[event.node] = event.error
        for key, value in update.items():
            if key in ("errors", "done") or key not in _VIEW_FIELDS:
                continue
            setattr(self.view, key, value)
        if "experiences" in update:
            self.view.experiences_loaded = bool(update["experiences"])


def new_run(base: BriefDeps) -> BriefRun:
    """의존성을 복사해 이벤트 큐를 연결하고, 이 실행 전용 그래프(체크포인터 포함)를 만든다."""
    sink = _Sink()
    graph = make_brief_graph(dataclasses.replace(base, on_event=sink))
    return BriefRun(graph=graph, sink=sink)


def _launch(run: BriefRun, work: Callable[[], BriefStep]) -> None:
    run.finished = False
    run.step = None
    run.failure = None
    run.view.failed = False

    def target() -> None:
        try:
            run.step = work()
            run.thread_id = run.step.thread_id
        except Exception:
            logger.exception("브리프 그래프 실행 실패")
            run.view.failed = True
            run.failure = FRIENDLY_ERROR
        finally:
            run.finished = True

    run.thread = threading.Thread(target=target, name="brief-run", daemon=True)
    run.thread.start()


def start(run: BriefRun, posting_text: str, corp_code: str | None = None) -> None:
    """공고 텍스트로 그래프를 시작한다(백그라운드)."""
    _launch(
        run, lambda: start_brief(run.graph, posting_text=posting_text, corp_code_override=corp_code)
    )


def resume(run: BriefRun, corp_code: str | None) -> None:
    """회사 후보 선택으로 그래프를 재개한다(백그라운드). `None`은 해당 없음."""
    thread_id = run.thread_id
    if thread_id is None:
        raise RuntimeError("재개할 실행이 없습니다")
    _launch(run, lambda: resume_brief(run.graph, thread_id, corp_code))
