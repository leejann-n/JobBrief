"""진행 상자: 실제로 끝났을 때만 완료, 실패하면 실패(가짜 느린 그래프, 외부 호출 없음)."""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.graph.brief_graph import BriefStep
from jobbrief.graph.state import BriefEvent
from jobbrief.ui import runner


def _progress_app() -> None:
    import streamlit as st

    from jobbrief.ui.components import render_progress

    render_progress(st.session_state["run"], st.empty())


class SlowGraph:
    """첫 노드를 시작만 해 두고 `gate`가 열릴 때까지 끝나지 않는 그래프."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, fails: bool) -> None:
        self.gate = threading.Event()
        self.started = threading.Event()
        self.run = runner.BriefRun(graph=None, sink=runner._Sink())
        self.fails = fails
        monkeypatch.setattr(runner, "start_brief", self._work)
        runner.start(self.run, "공고")
        assert self.started.wait(5)
        self.run.drain()

    def _work(self, graph: object, **_: object) -> BriefStep:
        self.run.sink(BriefEvent(node="parse_posting", status="start"))
        self.started.set()
        self.gate.wait(10)
        if self.fails:
            raise RuntimeError("가짜 실패")
        self.run.sink(BriefEvent(node="parse_posting", status="done", seconds=0.1))
        return BriefStep(thread_id="t")

    def finish(self) -> None:
        self.gate.set()
        assert self.run.thread is not None
        self.run.thread.join(5)
        self.run.drain()


@pytest.fixture
def slow(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Iterator[SlowGraph]:
    graph = SlowGraph(monkeypatch, fails=request.param)
    yield graph
    graph.gate.set()


def _sections_app() -> None:
    import streamlit as st

    from jobbrief.ui.commentary import render_gap, render_risks
    from jobbrief.ui.headline import render_key_points
    from jobbrief.ui.sections import render_company, render_news

    view = st.session_state["run"].view
    for render in (render_key_points, render_company, render_news, render_risks, render_gap):
        render(view)


def _section_texts(run: runner.BriefRun) -> str:
    at = AppTest.from_function(_sections_app, default_timeout=30)
    at.session_state["run"] = run
    at.run()
    assert not at.exception
    return "\n".join([*(c.value for c in at.caption), *(m.value for m in at.markdown)])


@pytest.mark.parametrize("slow", [True], indirect=True)
def test_unfinished_sections_say_failed_after_a_failure(slow: SlowGraph) -> None:
    assert "진행 중 · " in _section_texts(slow.run)

    slow.finish()

    texts = _section_texts(slow.run)
    assert "진행 중 · " not in texts
    assert texts.count("실패 · ") == 5  # 머리기사·경제면·공시·해설·칼럼


def _status(run: runner.BriefRun) -> tuple[str, str]:
    at = AppTest.from_function(_progress_app, default_timeout=30)
    at.session_state["run"] = run
    at.run()
    assert not at.exception
    [box] = at.status
    return box.label, box.state


@pytest.mark.parametrize("slow", [False], indirect=True)
def test_box_stays_running_until_the_graph_really_ends(slow: SlowGraph) -> None:
    assert _status(slow.run) == ("브리프를 만드는 중…", "running")

    slow.finish()

    assert _status(slow.run) == ("브리프 완성", "complete")


@pytest.mark.parametrize("slow", [True], indirect=True)
def test_box_shows_failure_when_the_graph_fails(slow: SlowGraph) -> None:
    assert _status(slow.run) == ("브리프를 만드는 중…", "running")

    slow.finish()

    assert _status(slow.run) == ("브리프 생성 실패", "error")
