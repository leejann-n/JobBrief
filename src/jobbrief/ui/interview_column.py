"""3면 본문(질문 지면·답변 연습·편집자 의견)과 '면접 전 체크' 단."""

from __future__ import annotations

from html import escape

import streamlit as st

from jobbrief.graph.experience_names import DELETED
from jobbrief.graph.footnotes import (
    MAX_MARKS,
    Footnotes,
    basis_sources,
    citation_note,
    experience_note,
    question_note,
)
from jobbrief.graph.render import STRENGTH_LABEL
from jobbrief.interview.review import (
    CHARS_PER_MIN_FAST,
    CHARS_PER_MIN_SLOW,
    TARGET_SECONDS,
    answer_stats,
    stats_text,
)
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import (
    CATEGORY_LABELS,
    DIFFICULTY_LABELS,
    AnswerReview,
    InterviewQuestion,
)
from jobbrief.ui.components import md_safe
from jobbrief.ui.page_notes import VISIBLE_ITEMS, sup_html

FOOTNOTE_PREFIX = "jb3-fn"  # 1·2면 각주와 한 문서에 함께 있어 번호 ID를 나눈다
SCORE_LABELS = {
    "answers_question": "질문에 직접 답함",
    "specificity": "구체성",
    "company_link": "회사·직무 연결",
    "delivery": "전달력",
}
STAR_LABELS = {"situation": "상황", "task": "과제", "action": "행동", "result": "결과"}


def _line(text: str) -> str:
    return escape(" ".join(text.split()))


def _html(body: str) -> None:
    st.markdown(body, unsafe_allow_html=True, anchors=False)


def length_guide() -> str:
    """권장 답변 분량: 적정 낭독 시간을 분당 글자 수로 바꾼 값."""
    low, high = TARGET_SECONDS
    chars_low = low * CHARS_PER_MIN_SLOW // 60
    chars_high = high * CHARS_PER_MIN_FAST // 60
    return f"권장 {chars_low}~{chars_high}자 · 말하기 {low}~{high}초"


def render_head(total: int) -> None:
    """지면 머리: 큰 제목(질문 수는 실제 값)."""
    _html(f'<p class="jb-kicker">가상 인터뷰</p><h2>면접관이 물을 {total}가지, 미리 답해 보기</h2>')


def _material(q: InterviewQuestion, exps: dict[str, Experience]) -> str:
    """답변 재료: 질문에 연결된 경험의 제목과 결과."""
    lines = []
    for exp_id in q.related.experience_ids:
        exp = exps.get(exp_id)
        parts = [exp.title, *exp.results] if exp else [DELETED]
        lines.append(_line(" · ".join(parts)))
    return "<br>".join(lines) or "연결된 경험이 없습니다."


def render_question(
    number: int,
    q: InterviewQuestion,
    exps: dict[str, Experience],
    footnotes: Footnotes,
    *,
    from_posting: bool,
    practicing: bool,
) -> None:
    """질문 한 건: 번호·분류, 질문, 묻는 이유와 답변 재료, 좋은 답변 요소 접기."""
    cited = [citation_note(c) for c in q.related.citations[:MAX_MARKS]]
    cited += [question_note(i, from_posting=from_posting) for i in q.related.essay_question_ids]
    asked = footnotes.add(cited)
    material = footnotes.add([experience_note(i) for i in q.related.experience_ids])
    head = [
        f"질문 {number}",
        CATEGORY_LABELS.get(q.category, q.category),
        DIFFICULTY_LABELS.get(q.difficulty, q.difficulty),
    ]
    if practicing:
        head.append("연습 중")
    _html(
        f'<div class="jb-qhead">{" · ".join(head)}</div>'
        f'<h4 class="jb-q"><span class="jb-ask">문.</span> {_line(q.question)}'
        f"{sup_html(asked, FOOTNOTE_PREFIX)}</h4>"
        '<div class="jb-two jb-qa">'
        f"<div><b>묻는 이유</b><div>{_line(q.intent) or '설명이 없습니다.'}</div></div>"
        f"<div><b>답변 재료</b><div>{_material(q, exps)}"
        f"{sup_html(material, FOOTNOTE_PREFIX)}</div></div></div>"
    )
    if q.good_answer_points:
        with st.expander("좋은 답변 요소"):
            for point in q.good_answer_points:
                st.markdown(f"- {md_safe(point)}")


def answer_count(answer: str) -> str:
    """답변 입력칸 아래 한 줄: 지금 글자 수와 권장 분량."""
    return md_safe(f"지금 {answer_stats(answer).char_count}자 · {length_guide()}")


def _review_folds(review: AnswerReview) -> None:
    with st.expander("점수 근거"):
        for key, label in SCORE_LABELS.items():
            st.markdown(f"- {label}: {md_safe(getattr(review.scores, key).reason)}")
    if review.star:
        with st.expander("STAR 점검"):
            for key, label in STAR_LABELS.items():
                item = getattr(review.star, key)
                mark = "있음" if item.present else "없음"
                st.markdown(f"- {label} · {mark}: {md_safe(item.comment)}")
    if review.structure_suggestion:
        with st.expander("답변 구조 제안"):
            for i, step in enumerate(review.structure_suggestion, start=1):
                st.markdown(f"{i}. {md_safe(step)}")
    if review.follow_ups:
        with st.expander("예상 꼬리 질문"):
            for f in review.follow_ups:
                st.markdown(f"- {md_safe(f)}")


def render_opinion(review: AnswerReview, *, key: str = "jb-opinion") -> None:
    """편집자 의견: 점수 4칸과 고칠 점. 나머지는 접기. 여럿이면 `jb-opinion-…` 키를 준다."""
    with st.container(key=key):
        _html('<p class="jb-kicker">편집자 의견</p>')
        cols = st.columns(len(SCORE_LABELS))
        for col, (key, label) in zip(cols, SCORE_LABELS.items(), strict=True):
            col.metric(label, f"{getattr(review.scores, key).score} / 5")
        if review.improvements:
            st.markdown("**고칠 점**")
            for imp in review.improvements:
                st.markdown(f"- {md_safe(imp.problem)}  \n  → {md_safe(imp.how_to_fix)}")
        _review_folds(review)
        st.caption(md_safe(stats_text(review.stats)))
        for note in review.notes:
            st.caption(f"참고: {md_safe(note)}")


def _progress(done: int, total: int) -> str:
    bar = '<span class="on"></span>' * done + "<span></span>" * (total - done)
    return (
        f"<h3>연습 현황</h3><div>{total}개 중 <strong>{done}개</strong> 연습</div>"
        f'<div class="jb-bar" aria-hidden="true">{bar}</div>'
    )


def _memo(brief: JobBrief, footnotes: Footnotes) -> str:
    """꼭 외워 갈 것: 회사가 밝힌 과제(출처 각주)와 보완할 점(부족 → 일부)."""
    rows = []
    for i, item in enumerate(brief.business_direction[:VISIBLE_ITEMS], start=1):
        numbers = footnotes.add(basis_sources(brief, f"dir:{i}"))
        sup = sup_html(numbers, FOOTNOTE_PREFIX)
        rows.append(f"회사가 밝힌 과제: {_line(item.title)}{sup}")
    weak = [g for s in ("none", "partial") for g in brief.gaps if g.strength == s]
    rows += [
        f"보완할 점: {_line(g.requirement)} ({STRENGTH_LABEL[g.strength]})"
        for g in weak[:VISIBLE_ITEMS]
    ]
    body = "".join(f'<p class="jb-hook">{r}</p>' for r in rows)
    empty = '<p class="jb-hook">데이터 없음</p>'
    return f"<h3>꼭 외워 갈 것</h3>{body or empty}"


def render_checklist(brief: JobBrief, done: int, total: int, footnotes: Footnotes) -> None:
    """면접 전 체크: 연습 현황과 외워 갈 것."""
    _html(f'<p class="jb-kicker">면접 전 체크</p>{_progress(done, total)}{_memo(brief, footnotes)}')
