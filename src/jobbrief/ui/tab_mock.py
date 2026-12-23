"""3면 '모의 면접' 탭: 질문 5개를 채팅으로 진행하고, 끝나면 답변별 피드백을 한꺼번에 보여 준다.

데모 모드에서는 LLM을 부르지 않고, 저장된 가상 면접 한 판을 한 발화씩 다시 보여 준다.
"""

from __future__ import annotations

import logging

import streamlit as st

from jobbrief.graph.experience_names import experience_titles, with_experience_titles
from jobbrief.interview.mock import MAX_ANSWER_CHARS, MAX_FOLLOW_UPS, MockSession
from jobbrief.interview.mock_select import DEFAULT_COUNT, select_questions
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import InterviewResult, MockRecord, MockSummary
from jobbrief.ui.demo import demo_notice, is_demo
from jobbrief.ui.mock_column import (
    question_texts,
    render_head,
    render_summary,
    render_turns,
)
from jobbrief.ui.notice import notice
from jobbrief.ui.state import get_llm, load_mock_record, save_mock_record

logger = logging.getLogger(__name__)


def _session_key(brief: JobBrief, result: InterviewResult) -> str:
    return f"mock_{brief.id}_{result.set_id}"


def _show_summary(record: MockRecord, experiences: list[Experience]) -> None:
    """저장된 한 판의 종합 의견(피드백이 없으면 안내만)."""
    if record.summary is not None:
        summary = with_experience_titles(record.summary, experience_titles(experiences))
        render_summary(summary, question_texts(record.turns))
    elif record.finished:
        st.caption("피드백이 만들어지지 않은 채 끝난 면접입니다.")


def _show_record(record: MockRecord, experiences: list[Experience]) -> None:
    """저장된 한 판 전체: 대화와, 끝났다면 종합 의견."""
    render_turns(record.turns)
    _show_summary(record, experiences)


def _replay(brief: JobBrief, record: MockRecord | None, experiences: list[Experience]) -> None:
    """데모: 저장된 한 판을 '다음 발화 보기'로 한 발화씩 연다. 입력은 막혀 있다."""
    demo_notice()
    if record is None:
        st.caption("저장된 모의 면접 예시가 없습니다.")
        return
    shown_key = f"mock_replay_{brief.id}"
    shown = min(st.session_state.get(shown_key, 1), len(record.turns))
    render_head(len(record.question_ids), MAX_FOLLOW_UPS)
    render_turns(record.turns[:shown])
    if shown < len(record.turns):
        if st.button("다음 발화 보기", type="primary", key=f"mock_next_{brief.id}"):
            st.session_state[shown_key] = shown + 1
            st.rerun()
    else:
        _show_summary(record, experiences)
        if st.button("처음부터 다시 보기", key=f"mock_again_{brief.id}"):
            st.session_state[shown_key] = 1
            st.rerun()
    st.chat_input("데모에서는 입력할 수 없습니다", disabled=True, key=f"mock_in_{brief.id}")


def _start_panel(
    brief: JobBrief,
    result: InterviewResult,
    experiences: list[Experience],
    record: MockRecord | None,
) -> None:
    """시작 화면: 새로 시작하기, 이어하기, 지난 기록."""
    count = min(DEFAULT_COUNT, len(result.questions))
    render_head(count, MAX_FOLLOW_UPS)
    key = _session_key(brief, result)
    if st.button("모의 면접 시작", type="primary", key=f"mock_start_{brief.id}"):
        session = MockSession(brief, select_questions(result.questions, count), llm=get_llm())
        session.start()
        save_mock_record(session.to_record(set_id=result.set_id))
        st.session_state[key] = session
        st.rerun()
    if record is None:
        return
    resumable = not record.finished and record.set_id == result.set_id and record.turns
    if resumable:
        if st.button("이어서 하기", key=f"mock_resume_{brief.id}"):
            by_id = {q.id: q for q in result.questions}
            questions = [by_id[i] for i in record.question_ids if i in by_id]
            st.session_state[key] = MockSession.resume(brief, questions, record, llm=get_llm())
            st.rerun()
    else:
        st.markdown("**지난 모의 면접**")
        _show_record(record, experiences)


def _finish(
    brief: JobBrief,
    session: MockSession,
    set_id: str,
    experiences: list[Experience],
    key: str,
) -> None:
    """면접이 끝난 뒤: 답변별 피드백을 만들어 저장하고 종합 의견을 보여 준다."""
    summary_key = f"{key}_summary"
    summary: MockSummary | None = st.session_state.get(summary_key)
    if summary is None:
        with st.spinner("답변별 피드백을 만드는 중… (약 1분)"):
            summary = session.summarize(experiences)
        save_mock_record(session.to_record(set_id=set_id, summary=summary))
        st.session_state[summary_key] = summary
    named = with_experience_titles(summary, experience_titles(experiences))
    render_summary(named, question_texts(session.turns))
    if st.button("새 모의 면접", key=f"mock_new_{brief.id}"):
        for k in (summary_key, key):
            st.session_state.pop(k, None)
        st.rerun()


def _live(
    brief: JobBrief,
    result: InterviewResult,
    session: MockSession,
    experiences: list[Experience],
    key: str,
) -> None:
    """진행 중인 면접: 대화 기록과 답변 입력. 답변마다 기록을 저장한다."""
    render_head(len(session.questions), session.max_follow_ups)
    render_turns(session.turns)
    if session.finished:
        _finish(brief, session, result.set_id, experiences, key)
        return
    text = st.chat_input("답변을 입력하세요", max_chars=MAX_ANSWER_CHARS, key=f"{key}_input")
    if not text:
        return
    try:
        with st.spinner("면접관이 답변을 듣는 중…"):
            session.answer(text)
    except ValueError as exc:
        notice("warning", str(exc))
        return
    except Exception:
        logger.exception("모의 면접 진행 실패")
        notice("error", "면접관의 응답을 받지 못했습니다. 같은 답변을 다시 보내 주세요.")
        return
    save_mock_record(session.to_record(set_id=result.set_id))
    st.rerun()


def render_mock_tab(
    brief: JobBrief, experiences: list[Experience], result: InterviewResult | None
) -> None:
    """'모의 면접' 탭 전체."""
    record = load_mock_record(brief.id)
    if is_demo():
        _replay(brief, record, experiences)
        return
    if result is None or not result.questions:
        st.caption("먼저 '질문별 연습'에서 예상 질문을 만들어 주세요.")
        return
    key = _session_key(brief, result)
    session: MockSession | None = st.session_state.get(key)
    if session is None:
        _start_panel(brief, result, experiences, record)
    else:
        _live(brief, result, session, experiences, key)
