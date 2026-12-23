"""탭 1. 분석: 공고 입력 → 브리프 만들기 → 섹션이 완성되는 대로 순차 표시."""

from __future__ import annotations

import logging
import time

import streamlit as st

from jobbrief.graph.experience_names import with_experience_titles
from jobbrief.graph.render import render_markdown
from jobbrief.ui import runner
from jobbrief.ui.commentary import render_gap, render_risks
from jobbrief.ui.components import has_financial_data, render_progress
from jobbrief.ui.demo import demo_notice, is_demo
from jobbrief.ui.finance_qa import render_finance_qa
from jobbrief.ui.headline import render_key_points, render_sources
from jobbrief.ui.notice import notice
from jobbrief.ui.runner import BriefRun, BriefView, view_from_brief
from jobbrief.ui.sections import render_company, render_news
from jobbrief.ui.state import (
    current_brief,
    experience_names,
    experience_store,
    get_base_deps,
    set_brief,
)

logger = logging.getLogger(__name__)
NO_COMPANY_LABEL = "해당 없음 (DART 데이터 없이 진행)"
POLL_SECONDS = 0.2


def _page_slots() -> dict[str, st.delta_generator.DeltaGenerator]:
    """1면 배치: 머리기사, 3단(경제면·해설·칼럼), 공시 단신."""
    slots = {"key": st.empty()}
    with st.container(key="jb-spread"):
        columns = st.columns([1, 1.3, 1])
        for name, column in zip(("company", "risks", "gap"), columns, strict=True):
            slots[name] = column.empty()
        slots["finance_qa"] = columns[0].container()  # 경제면 바로 아래(분석이 끝난 뒤에만 그린다)
    slots["news"] = st.empty()
    return slots


def _draw_sections(slots: dict[str, st.delta_generator.DeltaGenerator], view: BriefView) -> None:
    """섹션 자리마다 현재 뷰를 다시 그린다(끝난 섹션은 내용, 아닌 섹션은 '분석 중')."""
    view = with_experience_titles(view, experience_names())  # 문장 속 경험 ID를 제목으로
    for name, render in (
        ("key", render_key_points),
        ("company", render_company),
        ("news", render_news),
        ("risks", render_risks),
        ("gap", render_gap),
    ):
        with slots[name].container():
            render(view)
    if "sources" in slots:
        with slots["sources"].container():
            render_sources(view)


def _finish(run: BriefRun) -> None:
    """실행이 끝났을 때: 브리프가 나오면 현재 브리프로 올린다."""
    if run.step and run.step.brief:
        set_brief(run.step.brief, keep_run=True)


def _pump(run: BriefRun, progress, slots) -> None:
    """실행이 끝날 때까지 큐를 비우며 화면을 갱신한다(스크립트 스레드에서만 위젯을 그린다)."""
    while run.running or not run.sink.events.empty():
        if run.drain():
            render_progress(run, progress)
            _draw_sections(slots, run.view)
        else:
            time.sleep(POLL_SECONDS)
    run.drain()
    _finish(run)
    st.rerun()


def _choice_form(run: BriefRun) -> None:
    """회사 후보가 여러 개일 때 선택 화면. 확인하면 같은 thread_id로 그래프를 재개한다."""
    request = run.step.request  # type: ignore[union-attr]
    candidates = request["candidates"]
    labels = {
        f"{c['corp_name']} ({c['stock_code'] or '비상장'}) · {c['corp_code']}": c["corp_code"]
        for c in candidates
    }
    labels[NO_COMPANY_LABEL] = ""
    notice(
        "warning",
        f"'{request['company_name']}'에 해당하는 회사 후보가 여러 개입니다. 어느 회사인가요?",
    )
    picked = st.radio("회사 선택", list(labels), key=f"choice_{run.thread_id}")
    if st.button("이 회사로 계속", type="primary"):
        runner.resume(run, labels[picked] or None)
        st.rerun()


def _posting_form(*, has_brief: bool, busy: bool) -> None:
    """공고 입력. 브리프가 없을 때만 펼쳐 둔다. 누르면 실행을 시작하고 다시 그린다."""
    demo = is_demo()  # 데모는 입력도 생성도 막고, 저장된 예시만 보여 준다
    with st.expander("새 공고 분석하기", expanded=not has_brief and not demo):
        text = st.text_area(
            "채용 공고 텍스트",
            key="posting_text",
            height=200,
            placeholder="채용 공고를 그대로 붙여넣으세요(자격 요건, 우대 사항, 자소서 문항 포함).",
            disabled=demo,
        )
        if demo:
            demo_notice()
        if not st.button("브리프 만들기", type="primary", disabled=busy or demo):
            return
        if not text.strip():
            notice("warning", "공고 텍스트를 입력해 주세요.")
            return
        try:
            run = runner.new_run(get_base_deps())
        except Exception:
            logger.exception("의존성 준비 실패")
            notice("error", "앱을 준비하지 못했습니다. `.env`의 API 키 설정을 확인해 주세요.")
            return
        st.session_state["run"] = run
        st.session_state["brief"] = None
        runner.start(run, text)
        st.rerun()


def render_analysis_tab() -> None:
    """분석 탭 전체."""
    run: BriefRun | None = st.session_state.get("run")
    _posting_form(has_brief=current_brief() is not None, busy=run is not None and run.running)

    brief = current_brief()
    if run is None and brief is None:
        st.caption(
            "공고를 붙여넣고 [브리프 만들기]를 누르거나, 사이드바에서 저장된 브리프를 불러오세요."
        )
        return

    progress = st.empty()
    if run is not None:
        render_progress(run, progress)
    if run is not None and run.failure:
        notice("error", run.failure)
    awaiting_choice = run is not None and not run.running and run.step and run.step.request
    if awaiting_choice:  # 진행 상태 바로 아래에 둬서 눈에 띄게
        _choice_form(run)
    slots = _page_slots()
    download = st.empty()  # 지면 하단(출처 위). 브리프가 없을 때는 자리도 남기지 않는다
    slots["sources"] = st.empty()  # 출처 목록은 지면 맨 아래(AI 안내 바로 위)
    # 실행 중·선택 대기·실패 땐 실행 뷰, 그 외엔 완성된(또는 불러온) 브리프
    show_run_view = run is not None and (
        run.running or run.failure or not (run.step and run.step.brief)
    )
    _draw_sections(slots, run.view if show_run_view else view_from_brief(brief))
    if run is not None and run.running:
        _pump(run, progress, slots)
    elif brief is not None and not awaiting_choice:
        if has_financial_data(brief):
            with slots["finance_qa"]:
                render_finance_qa(brief)
        with download.container(key="jb-download"):
            st.download_button(
                "마크다운 다운로드",
                render_markdown(brief, experience_store().load()),
                file_name=f"{brief.id}.md",
                mime="text/markdown",
            )
