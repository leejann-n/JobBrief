"""1면 경제면 아래 "숫자로 물어보기": 재무 숫자를 자연어로 묻고, 표·한 줄 답·실행한 SQL·출처를 본다.

- 표와 한 줄 답은 코드가 DB 결과로 만든다(LLM은 SQL만 낸다). 모든 숫자는 DB 값이다.
- 데모 모드는 입력칸을 막고 저장된 예시(`data/demo/finance_qa.json`)만 버튼으로 보여 준다.
"""

from __future__ import annotations

import logging
from datetime import date
from html import escape

import streamlit as st

from jobbrief.analysis.finance_qa import MAX_QUESTION_CHARS, ask_finance
from jobbrief.config import get_settings
from jobbrief.db.connection import connect_readonly
from jobbrief.db.sandbox import build_sandbox
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.finance_qa import FinanceAnswer, FinanceQaDemo
from jobbrief.ui.demo import demo_notice, is_demo
from jobbrief.ui.notice import notice
from jobbrief.ui.sections import section_head
from jobbrief.ui.state import get_llm

logger = logging.getLogger(__name__)
DEMO_FILE = "finance_qa.json"
PLACEHOLDER = "예: 삼성전자 작년 영업이익이 얼마였어?"
PICK_KEY = "jb_fq_pick"  # 데모: 고른 예시 id
ANSWER_KEY = "jb_fq_answer"  # 라이브: 마지막 답


def load_demo_examples() -> FinanceQaDemo | None:
    """저장된 데모 질의 예시. 파일이 없거나 읽을 수 없으면 None."""
    path = get_settings().demo_data_dir / DEMO_FILE
    try:
        return FinanceQaDemo.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.exception("재무 질의 데모 예시를 읽지 못했습니다")
        return None


def answer_table_html(answer: FinanceAnswer) -> str:
    """결과 표 HTML(열 라벨·값은 이스케이프). 행이 없으면 빈 문자열."""
    if not answer.display_rows:
        return ""
    head = "".join(f'<th scope="col">{escape(c.label)}</th>' for c in answer.columns)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(cell)}</td>" for cell in row) + "</tr>"
        for row in answer.display_rows
    )
    return (
        f'<div class="jb-fin-wrap"><table class="jb-fin"><thead><tr>{head}</tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    )


def sentence_html(sentence: str) -> str:
    """코드가 만든 한 줄 답(여러 줄이면 줄바꿈 유지)."""
    lines = "<br>".join(escape(line) for line in sentence.splitlines())
    return f'<p class="jb-fq-sentence">{lines}</p>'


def render_answer(answer: FinanceAnswer) -> None:
    """질문 하나의 결과: 한 줄 답, 표, 접힌 SQL, 출처. 거절·실패는 이유만 보인다."""
    st.markdown(f'<p class="jb-fq-q">Q. {escape(answer.question)}</p>', unsafe_allow_html=True)
    if answer.status != "answered":
        notice("info" if answer.status == "refused" else "warning", answer.message)
    else:
        st.markdown(
            sentence_html(answer.sentence) + answer_table_html(answer), unsafe_allow_html=True
        )
        if answer.truncated:
            st.caption("결과가 많아 일부 행만 표시했습니다.")
    if answer.sql:
        with st.expander("실행한 SQL"):
            st.code(answer.sql, language="sql", wrap_lines=True)  # 좁은 열이라 줄바꿈
    if answer.status == "answered" and answer.source_note:
        st.markdown(
            f'<p class="jb-footnote">{escape(answer.source_note)}</p>', unsafe_allow_html=True
        )


def _ask(question: str, brief: JobBrief | None) -> FinanceAnswer:
    """실제 DB의 허용 표를 복사한 메모리 DB에서 질문 하나에 답한다(질문마다 LLM 1회)."""
    source = connect_readonly()
    try:
        box = build_sandbox(source)
    finally:
        source.close()
    try:
        return ask_finance(
            question,
            llm=get_llm(),
            box=box,
            as_of=date.today(),
            default_company=brief.posting.company_name if brief else None,
        )
    finally:
        box.close()


def _render_demo() -> None:
    """데모: 입력칸은 막고 저장된 예시 버튼만."""
    st.text_input("질문", placeholder=PLACEHOLDER, disabled=True, key="jb_fq_demo_input")
    demo_notice()
    demo = load_demo_examples()
    if demo is None:
        notice("warning", "저장된 질의 예시를 불러오지 못했습니다.")
        return
    st.caption(f"저장된 예시를 눌러 보세요. ({demo.as_of} 기준 DART 재무제표)")
    for example in demo.examples:
        if st.button(example.answer.question, key=f"jb_fq_ex_{example.id}", width="stretch"):
            st.session_state[PICK_KEY] = example.id
    picked = st.session_state.get(PICK_KEY)
    chosen = next((e for e in demo.examples if e.id == picked), None)
    if chosen is not None:
        render_answer(chosen.answer)


def _render_live(brief: JobBrief | None) -> None:
    """실제 실행: 질문을 받아 답한다."""
    with st.form("jb_fq_form", border=False):
        text = st.text_input(
            "질문", placeholder=PLACEHOLDER, max_chars=MAX_QUESTION_CHARS, key="jb_fq_question"
        )
        submitted = st.form_submit_button("물어보기", type="primary")
    if submitted:
        if not text.strip():
            notice("warning", "질문을 입력해 주세요.")
        else:
            with st.spinner("조회 중…"):
                try:
                    st.session_state[ANSWER_KEY] = _ask(text, brief)
                except Exception:
                    logger.exception("재무 질의 실패")
                    st.session_state.pop(ANSWER_KEY, None)
                    notice(
                        "error",
                        "질의를 처리하지 못했습니다. 재무 DB와 API 키 설정을 확인해 주세요.",
                    )
    answer: FinanceAnswer | None = st.session_state.get(ANSWER_KEY)
    if answer is not None:
        render_answer(answer)


def render_finance_qa(brief: JobBrief | None) -> None:
    """경제면 아래 질의 영역."""
    section_head("경제면", "숫자로 물어보기")
    if not is_demo():
        st.caption(
            "적재된 DART 재무제표에서 숫자를 찾아 줍니다. LLM은 조회 계획만 세우고, "
            "표와 문장의 숫자는 DB 값을 코드가 옮깁니다."
        )
    if is_demo():
        _render_demo()
    else:
        _render_live(brief)
