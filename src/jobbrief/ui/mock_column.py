"""3면 '모의 면접' 지면: 대화 기록(채팅)과 면접이 끝난 뒤의 종합 의견."""

from __future__ import annotations

from html import escape

import streamlit as st

from jobbrief.schemas.interview import MockSummary, MockTurn
from jobbrief.ui.components import md_safe
from jobbrief.ui.interview_column import SCORE_LABELS, render_opinion
from jobbrief.ui.notice import notice

TURN_LABELS = {"question": "질문", "follow_up": "꼬리 질문", "answer": "내 답변"}


def _html(body: str) -> None:
    st.markdown(body, unsafe_allow_html=True, anchors=False)


def render_head(total: int, max_follow_ups: int) -> None:
    """지면 머리: 큰 제목과 진행 방식 한 줄."""
    _html(f'<p class="jb-kicker">모의 면접</p><h2>면접관과 마주 앉은 {total}문 {total}답</h2>')
    st.caption(
        f"준비 질문 {total}개 · 한 질문에 꼬리 질문은 최대 {max_follow_ups}번 · "
        "면접 중에는 피드백이 없고, 끝난 뒤 한꺼번에 나옵니다."
    )


def render_turns(turns: list[MockTurn]) -> None:
    """대화를 채팅 말풍선으로 그린다. 면접관은 왼쪽(assistant), 지원자는 오른쪽(user)이다."""
    for turn in turns:
        who = "assistant" if turn.speaker == "interviewer" else "user"
        with st.chat_message(who):
            if turn.kind == "follow_up":
                st.caption(TURN_LABELS["follow_up"])
            st.markdown(md_safe(turn.text))


def question_texts(turns: list[MockTurn]) -> dict[str, str]:
    """질문 ID → 면접관이 던진 준비 질문 문장(대화 기록에서)."""
    out: dict[str, str] = {}
    for t in turns:
        if t.kind == "question":
            out.setdefault(t.question_id, t.text)
    return out


def render_summary(summary: MockSummary, texts: dict[str, str]) -> None:
    """종합 의견: 점수 평균 4칸, 가장 약한 항목, 반복 지적, 질문별 편집자 의견."""
    _html('<p class="jb-kicker">면접 종료 · 종합 의견</p><h3>오늘의 면접을 돌아보며</h3>')
    st.caption(f"답변한 질문 {summary.answered}개 · 받은 꼬리 질문 {summary.follow_ups_asked}번")
    if summary.average_scores:
        cols = st.columns(len(SCORE_LABELS))
        for col, (axis, label) in zip(cols, SCORE_LABELS.items(), strict=True):
            col.metric(label, f"{summary.average_scores[axis]} / 5")
        if summary.weakest_axis:
            st.markdown(f"**가장 약한 항목**: {SCORE_LABELS[summary.weakest_axis]}")
    if summary.common_improvements:
        st.markdown("**여러 질문에서 반복된 지적**")
        for problem in summary.common_improvements:
            st.markdown(f"- {md_safe(problem)}")
    for qid, message in summary.errors.items():
        notice("warning", f"질문 {escape(qid)}의 피드백을 만들지 못했습니다: {message}")
    for review in summary.reviews:
        text = escape(texts.get(review.question_id, ""))
        _html(f'<h4 class="jb-q"><span class="jb-ask">문.</span> {text}</h4>')
        render_opinion(review, key=f"jb-opinion-{review.question_id}")
