"""탭 2. 서류 준비: 문항 해석 → 소재 추천 → 개요, 초안 첨삭."""

from __future__ import annotations

import logging
import re

import streamlit as st

from jobbrief.documents.interpret import interpret_questions
from jobbrief.documents.notes import question_notes
from jobbrief.documents.review import QUOTE_NOTE_PREFIX, count_chars, review_essay
from jobbrief.graph.documents_graph import DocumentsDeps, make_documents_graph, run_documents
from jobbrief.graph.experience_names import experience_titles, with_experience_titles
from jobbrief.graph.footnotes import Footnotes
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.documents import DocumentsResult, EssayReview
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.posting import EssayQuestion
from jobbrief.ui.components import md_safe, require_brief
from jobbrief.ui.demo import demo_notice, is_demo
from jobbrief.ui.desk import COUNT_HINT, desk
from jobbrief.ui.documents_column import FOOTNOTE_PREFIX, render_aside, render_main
from jobbrief.ui.notice import count_html, notice
from jobbrief.ui.page_notes import sources_html
from jobbrief.ui.state import (
    experience_names,
    experience_store,
    get_llm,
    load_documents,
    load_essay_review,
    save_documents,
    save_essay_review,
)

logger = logging.getLogger(__name__)
SUMMARY_CHARS = 24  # 문항 라벨에 남기는 원문 길이
_NUMBERING_RE = re.compile(r"^\s*(?:\[?\d+\]?[.)\]]|[Qq]\d+[.)])\s*")
_LIMIT_NOTE_RE = re.compile(r"\s*[(\[][^()\[\]]*\d+\s*자[^()\[\]]*[)\]]")
_REQUEST_RE = re.compile(
    r"(?:[을를])?\s*(?:구체적으로\s*)?(?:(?:서술|기술|작성|설명|기재)"
    r"(?:해|하여|하)\s*(?:주시기 바랍니다|주십시오|주세요|보세요|시오|십시오|세요)"
    r"|(?:적어|써)\s*(?:주시기 바랍니다|주십시오|주세요))[.\s]*$"
)
RUBRIC_LABELS = {
    "intent_fit": "문항 의도 부합",
    "structure": "구조(두괄식)",
    "specificity": "구체성",
    "company_fit": "회사·직무 연결",
    "readability": "가독성",
}


def _summary(text: str) -> str:
    """문항 원문에서 번호·글자 수 안내·요청 끝말을 떼고 앞부분만 남긴다(LLM 없음)."""
    text = _NUMBERING_RE.sub("", " ".join(text.split()))
    text = _LIMIT_NOTE_RE.sub("", text).strip()
    text = _REQUEST_RE.sub("", text).rstrip(" .?,")
    if len(text) <= SUMMARY_CHARS:
        return text
    cut = text[: SUMMARY_CHARS + 1]
    head = cut[: cut.rfind(" ")] if " " in cut else cut[:SUMMARY_CHARS]
    return head.rstrip(" .,") + "…"


def question_label(question: EssayQuestion) -> str:
    """문항 선택 라벨: "q1 · 지원 동기와 입사 후 목표 (700자)"."""
    limit = f" ({question.char_limit}자)" if question.char_limit else ""
    return f"{question.id} · {_summary(question.text)}{limit}"


def _questions(brief: JobBrief) -> list[EssayQuestion]:
    """공고의 자소서 문항. 없으면 사용자가 직접 입력한 문항 1개."""
    if brief.posting.essay_questions:
        return brief.posting.essay_questions
    notice(
        "info",
        "공고에서 자소서 문항을 찾지 못했습니다. 문항을 직접 입력하면 같은 방식으로 준비합니다.",
    )
    demo = is_demo()
    text = st.text_area("문항 직접 입력", key=f"custom_q_{brief.id}", height=80, disabled=demo)
    limit = st.number_input(
        "글자 수 제한(0이면 없음)", 0, 5000, 0, key=f"custom_lim_{brief.id}", disabled=demo
    )
    return (
        [EssayQuestion(id="q1", text=text.strip(), char_limit=limit or None)]
        if text.strip()
        else []
    )


def _render_review(review: EssayReview) -> None:
    cols = st.columns(len(RUBRIC_LABELS))
    for col, (key, label) in zip(cols, RUBRIC_LABELS.items(), strict=True):
        score = getattr(review.scores, key)
        col.metric(label, f"{score.score} / 5")
        col.caption(md_safe(score.reason))
    if review.strengths:
        st.markdown("**잘한 점**")
        for s in review.strengths:
            st.markdown(f"- {md_safe(s)}")
    if review.improvements:
        st.markdown("**고칠 점**")
        for imp in review.improvements:
            st.markdown(f"- {md_safe(imp.problem)}  \n  → {md_safe(imp.how_to_fix)}")
    for ex in review.rewrite_examples:
        with st.container(border=True):
            st.markdown(f"**원문** {md_safe(ex.original)}")
            st.markdown(f"**수정 예시** {md_safe(ex.suggestion)}")
            st.caption(md_safe(ex.reason))
    notes = [n for n in review.notes if not n.startswith(QUOTE_NOTE_PREFIX)]
    for label, items in (("더 필요한 정보", review.missing_info), ("참고", notes)):
        for item in items:
            st.caption(f"{label}: {md_safe(item)}")


def _review_section(brief: JobBrief, result: DocumentsResult, question: EssayQuestion) -> None:
    st.markdown("### 초안 첨삭 받기", anchors=False)
    demo = is_demo()
    draft = st.text_area(
        "내 초안", key=f"draft_{brief.id}_{question.id}", height=220, disabled=demo
    )
    if demo:
        demo_notice()
    chars = count_chars(draft, question.char_limit)
    limit = f" / {chars.limit}자" if chars.limit else ""
    msg = f"공백 포함 {chars.with_spaces}자{limit} · 공백 제외 {chars.without_spaces}자"
    if chars.over_limit:
        msg += f" (초과 {chars.over_by}자)"
    st.markdown(
        count_html(msg, over=chars.over_limit, limited=bool(chars.limit)), unsafe_allow_html=True
    )
    st.caption(COUNT_HINT)
    if st.button(
        "첨삭 받기",
        type="primary",
        disabled=demo or not draft.strip(),
        key=f"rev_{brief.id}_{question.id}",
    ):
        try:
            with st.spinner("초안을 첨삭하는 중…"):
                llm = get_llm()
                interp = next(
                    (i for i in result.interpretations if i.question_id == question.id), None
                )
                if interp is None:
                    interp = interpret_questions(brief, llm=llm, questions=[question])[0]
                review = review_essay(question, draft, question.char_limit, interp, brief, llm=llm)
                save_essay_review(brief.id, review, question)
        except Exception:
            logger.exception("첨삭 실패")
            notice("error", "첨삭 중 문제가 생겼습니다. 잠시 후 다시 시도해 주세요.")
    saved = load_essay_review(brief.id, question.id)
    if saved is not None:
        _render_review(with_experience_titles(saved, experience_names()))


def render_documents_tab() -> None:
    """서류 준비 탭 전체."""
    brief = require_brief()
    if brief is None:
        return
    questions = _questions(brief)
    if not questions:
        return
    experiences = experience_store().load()
    result = load_documents(brief.id)
    label = "서류 준비 다시 만들기" if result else "서류 준비 만들기"
    if is_demo():
        demo_notice()
    if st.button(
        label,
        type="primary" if result is None else "secondary",
        key=f"mk_doc_{brief.id}",
        disabled=is_demo(),
    ):
        try:
            with st.spinner("문항 해석 → 소재 추천 → 개요 설계 중… (약 1분)"):
                graph = make_documents_graph(DocumentsDeps(llm=get_llm()))
                result = run_documents(graph, brief, experiences, questions)
                save_documents(result, questions, experiences, brief)
        except Exception:
            logger.exception("서류 준비 실패")
            notice("error", "서류 준비 중 문제가 생겼습니다. 잠시 후 다시 시도해 주세요.")
        else:
            st.rerun()  # 위에 이미 그린 버튼 이름까지 새 상태로
    if result is None:
        st.caption("저장된 서류 준비 결과가 없습니다.")
        return
    if not experiences:
        notice(
            "warning", "경험 DB가 비어 있어 소재 추천이 제한됩니다. '내 경험' 탭에서 추가하세요."
        )
    for node, msg in result.errors.items():
        notice("warning", f"{node} 단계 실패: {msg}")
    by_id = {q.id: q for q in questions}
    chosen = st.radio(
        "오늘 다룰 문항",
        list(by_id),
        key=f"doc_q_{brief.id}",
        format_func=lambda i: question_label(by_id[i]),
        horizontal=True,
    )
    _render_desk(brief, result, by_id[chosen], {e.id: e for e in experiences})


def _render_desk(
    brief: JobBrief,
    result: DocumentsResult,
    question: EssayQuestion,
    exps: dict[str, Experience],
) -> None:
    """본문(해설·문단 설계·첨삭)과 취재 수첩 두 단, 아래에 출처."""
    titles = experience_titles(list(exps.values()))
    result = with_experience_titles(result, titles)  # 문장 속 경험 ID를 제목으로
    footnotes = Footnotes(titles)
    notes = question_notes(
        brief, result, question.id, footnotes, from_posting=bool(brief.posting.essay_questions)
    )
    main, aside = desk("documents")
    with main:
        render_main(result, question, notes)
        _review_section(brief, result, question)
    with aside:
        render_aside(result, question, exps, notes)
    if html := sources_html(footnotes.items, FOOTNOTE_PREFIX):
        st.markdown(html, unsafe_allow_html=True)
