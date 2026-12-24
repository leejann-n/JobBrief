"""탭 3. 면접 준비: 예상 질문 지면 → 질문 선택 → 답변 입력 → 편집자 의견."""

from __future__ import annotations

import logging

import streamlit as st

from jobbrief.graph.experience_names import experience_titles, with_experience_titles
from jobbrief.graph.footnotes import Footnotes
from jobbrief.graph.interview_graph import InterviewDeps, make_interview_graph, run_interview
from jobbrief.interview.premise import PREMISE_NOTE_PREFIX
from jobbrief.interview.review import review_answer
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import (
    CATEGORIES,
    CATEGORY_LABELS,
    InterviewQuestion,
    InterviewResult,
)
from jobbrief.ui.components import no_data, require_brief
from jobbrief.ui.demo import demo_notice, is_demo
from jobbrief.ui.desk import COUNT_HINT, desk
from jobbrief.ui.interview_column import (
    FOOTNOTE_PREFIX,
    answer_count,
    render_checklist,
    render_head,
    render_opinion,
    render_question,
)
from jobbrief.ui.notice import notice
from jobbrief.ui.page_notes import sources_html
from jobbrief.ui.state import (
    experience_store,
    get_llm,
    load_answer_review,
    load_interview,
    save_answer_review,
    save_interview,
)
from jobbrief.ui.tab_mock import render_mock_tab

logger = logging.getLogger(__name__)
ALL = "all"  # 분류 버튼의 "전체"
MODES = ["질문별 연습", "모의 면접"]  # 3면 연습 방식 버튼


def _answer_key(brief_id: str, set_id: str, question_id: str) -> str:
    # 키에 세트 ID를 넣어 옛 질문에 쓰던 답변이 새 질문에 남지 않게 한다
    return f"answer_{brief_id}_{set_id}_{question_id}"


def _keep_drafts(brief: JobBrief, result: InterviewResult) -> None:
    """분류를 바꿔 입력칸이 화면에서 빠져도 쓰던 답변이 지워지지 않게 다시 넣는다."""
    for q in result.questions:
        key = _answer_key(brief.id, result.set_id, q.id)
        if key in st.session_state:
            st.session_state[key] = st.session_state[key]


def _answer_section(
    brief: JobBrief, q: InterviewQuestion, experiences: list[Experience], set_id: str
) -> None:
    demo = is_demo()
    answer = st.text_area(
        "답. 내 답변 (말하듯 써 보세요)",
        key=_answer_key(brief.id, set_id, q.id),
        height=180,
        disabled=demo,
    )
    if demo:
        demo_notice()
    st.caption(answer_count(answer))
    st.caption(COUNT_HINT)
    if st.button(
        "피드백 받기",
        type="primary",
        disabled=demo or not answer.strip(),
        key=f"fb_{brief.id}_{q.id}",
    ):
        try:
            with st.spinner("답변을 검토하는 중…"):
                review = review_answer(q, answer, brief, experiences, llm=get_llm())
                save_answer_review(brief.id, review, q, set_id)
        except Exception:
            logger.exception("답변 피드백 실패")
            notice("error", "피드백 중 문제가 생겼습니다. 잠시 후 다시 시도해 주세요.")
    saved = load_answer_review(brief.id, q.id, set_id)
    if saved is not None:
        render_opinion(with_experience_titles(saved, experience_titles(experiences)))


def _generate(brief: JobBrief, experiences: list[Experience]) -> InterviewResult | None:
    try:
        with st.spinner("예상 질문을 만드는 중… (약 1분)"):
            graph = make_interview_graph(InterviewDeps(llm=get_llm()))
            result = run_interview(graph, brief, experiences)
            save_interview(result, experiences)
            return result
    except Exception:
        logger.exception("예상 질문 생성 실패")
        notice("error", "예상 질문을 만들지 못했습니다. 잠시 후 다시 시도해 주세요.")
        return None


def _category_filter(brief: JobBrief, result: InterviewResult) -> str:
    """분류 버튼(전체와 질문이 있는 분류만, 개수 표시)."""
    counts = {c: sum(q.category == c for q in result.questions) for c in CATEGORIES}
    labels = {ALL: f"전체 {len(result.questions)}"}
    labels |= {c: f"{CATEGORY_LABELS[c]} {n}" for c, n in counts.items() if n}
    return st.radio(
        "질문 분류",
        list(labels),
        format_func=labels.__getitem__,
        key=f"iqcat_{brief.id}_{result.set_id}",
        horizontal=True,
    )


def _render_desk(brief: JobBrief, result: InterviewResult, experiences: list[Experience]) -> None:
    """본문(질문 지면)과 면접 전 체크 두 단, 아래에 출처."""
    chosen = _category_filter(brief, result)
    selected_key = f"iq_{brief.id}_{result.set_id}"
    selected = st.session_state.get(selected_key)
    exps = {e.id: e for e in experiences}
    footnotes = Footnotes(experience_titles(experiences))
    main, aside = desk("interview")
    with main:
        for number, q in enumerate(result.questions, start=1):
            if chosen not in (ALL, q.category):
                continue
            render_question(
                number,
                q,
                exps,
                footnotes,
                from_posting=bool(brief.posting.essay_questions),
                practicing=q.id == selected,
            )
            if q.id == selected:
                _answer_section(brief, q, experiences, result.set_id)
            elif st.button("이 질문에 답하기", key=f"pick_{q.id}"):
                st.session_state[selected_key] = q.id
                st.rerun()
    with aside:  # 본문 다음에 그려 방금 받은 피드백까지 센다
        done = sum(
            load_answer_review(brief.id, q.id, result.set_id) is not None for q in result.questions
        )
        render_checklist(brief, done, len(result.questions), footnotes)
    if html := sources_html(footnotes.items, FOOTNOTE_PREFIX):
        st.markdown(html, unsafe_allow_html=True)


def render_interview_tab() -> None:
    """면접 준비 탭 전체: 질문별 연습과 모의 면접."""
    brief = require_brief()
    if brief is None:
        return
    experiences = experience_store().load()
    result = load_interview(brief.id)
    mode = st.segmented_control(
        "연습 방식",
        MODES,
        default=MODES[0],
        key=f"iv_mode_{brief.id}",
        label_visibility="collapsed",
    )
    if mode == MODES[1]:
        render_mock_tab(brief, experiences, result)
    else:  # 선택을 풀어 None이 되어도 질문별 연습을 보여 준다
        _render_practice(brief, experiences, result)


def _render_notes(notes: list[str]) -> None:
    """생성 안내. 전제 경고는 오탐이 잦을 수 있어 접힌 상세에 둔다."""
    premise = [n for n in notes if n.startswith(PREMISE_NOTE_PREFIX)]
    for note in notes:
        if note not in premise:
            st.caption(f"참고: {note}")
    if premise:
        with st.expander("상세: 질문 전제 확인"):
            for note in premise:
                st.caption(note)


def _render_practice(
    brief: JobBrief, experiences: list[Experience], result: InterviewResult | None
) -> None:
    """질문별 연습: 예상 질문 만들기, 질문 지면, 답변 입력과 편집자 의견."""
    label = "예상 질문 다시 만들기" if result else "예상 질문 만들기"
    if is_demo():
        demo_notice()
    if st.button(
        label,
        type="primary" if result is None else "secondary",
        key=f"mk_iv_{brief.id}",
        disabled=is_demo(),
    ):
        if _generate(brief, experiences) is not None:
            st.rerun()  # 위에 이미 그린 버튼 이름까지 새 상태로
    if result is None or not result.questions:
        st.caption("저장된 예상 질문이 없습니다.")
        if result is not None:
            no_data("질문을 만들지 못했습니다: " + "; ".join(result.errors.values()))
        return
    result = with_experience_titles(result, experience_titles(experiences))
    _keep_drafts(brief, result)
    render_head(len(result.questions))
    _render_notes(result.notes)
    _render_desk(brief, result, experiences)
