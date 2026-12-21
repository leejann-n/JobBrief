"""2면 본문(문항 해설·문단 설계)과 취재 수첩(소재·회사 연결 포인트)."""

from __future__ import annotations

from html import escape

import streamlit as st

from jobbrief.documents.notes import QuestionNotes
from jobbrief.documents.render import paragraph_target
from jobbrief.graph.experience_names import DELETED
from jobbrief.schemas.documents import DocumentsResult, MaterialChoice, Outline
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.posting import EssayQuestion
from jobbrief.ui.components import md_safe, no_data
from jobbrief.ui.notice import notice
from jobbrief.ui.page_notes import sup_html

FOOTNOTE_PREFIX = "jb2-fn"  # 1면 각주(jb-fn)와 한 문서에 함께 있어 번호 ID를 나눈다


def _line(text: str) -> str:
    return escape(" ".join(text.split()))


def _html(body: str) -> None:
    st.markdown(body, unsafe_allow_html=True, anchors=False)


def _list_box(title: str, items: list[str]) -> str:
    rows = "".join(f"<li>{_line(i)}</li>" for i in items) or "<li>해당 없음</li>"
    return f"<div><h4>{title}</h4><ul>{rows}</ul></div>"


def _explanation(result: DocumentsResult, question: EssayQuestion, numbers: list[int]) -> None:
    limit = f" ({question.char_limit}자)" if question.char_limit else ""
    head = (
        '<p class="jb-kicker">문항 해설</p><h2>이 문항이 묻는 것</h2>'
        f'<p class="jb-note">{escape(question.id)}{limit} · {_line(question.text)}</p>'
    )
    interp = next((i for i in result.interpretations if i.question_id == question.id), None)
    if interp is None:
        _html(head)
        no_data(result.errors.get("interpret_questions") or "이 문항의 해석이 없습니다.")
        return
    sup = sup_html(numbers, FOOTNOTE_PREFIX)
    _html(
        f'{head}<p class="jb-lead">{_line(interp.intent)}{sup}</p><div class="jb-two">'
        f"{_list_box('좋은 답변이 보여 줄 것', interp.what_good_answers_show)}"
        f"{_list_box('피해야 할 함정', interp.pitfalls)}</div>"
    )
    if interp.evaluated_competencies:
        with st.expander("평가 역량"):
            st.markdown(md_safe(", ".join(interp.evaluated_competencies)))


def _paragraph(index: int, role: str, detail: list[str]) -> str:
    return (
        f'<li><span class="jb-num">{index}</span><div><b>{_line(role)}</b>'
        f"<p>{' · '.join(_line(d) for d in detail)}</p></div></li>"
    )


def _outline(outline: Outline | None, limit: int | None, why: str) -> None:
    _html('<h3>문단 설계</h3><p class="jb-note">본문은 직접 쓰세요. 뼈대만 제안합니다.</p>')
    if outline is None:
        no_data(why)
        return
    rows = "".join(
        _paragraph(i, p.role, [paragraph_target(p.ratio, limit), *p.memo])
        for i, p in enumerate(outline.paragraphs, start=1)
    )
    _html(f'<ol class="jb-outline">{rows}</ol>')
    if outline.keywords_to_include:
        st.markdown("**넣을 키워드**: " + md_safe(", ".join(outline.keywords_to_include)))
    if outline.opening_tip:
        st.markdown(f"**도입 팁**: {md_safe(outline.opening_tip)}")
    for warning in outline.warnings:
        st.caption(f"주의 · {md_safe(warning)}")


def render_main(result: DocumentsResult, question: EssayQuestion, notes: QuestionNotes) -> None:
    """본문: 문항 해설과 문단 설계."""
    _explanation(result, question, notes.intent)
    outline = next((o for o in result.outlines if o.question_id == question.id), None)
    why = result.errors.get("design_outline") or "이 문항의 개요가 없습니다."
    _outline(outline, question.char_limit, why)


def _material(
    rank: str, choice: MaterialChoice, numbers: list[int], exps: dict[str, Experience]
) -> str:
    exp = exps.get(choice.experience_id)
    title = exp.title if exp else DELETED
    facts = " · ".join(_line(f) for f in [exp.role, *exp.results] if f) if exp else ""
    angle = f" 강조: {_line(choice.angle)}" if choice.angle else ""
    tag = "jb-tag" if rank == "추천" else "jb-tag jb-second"
    head = f'<div><b>{_line(title)}</b><span class="{tag}">{rank}</span></div>'
    return (
        f'<div class="jb-material">{head}'
        + (f"<p>{facts}</p>" if facts else "")
        + f"<p>{_line(choice.reason)}{angle}{sup_html(numbers, FOOTNOTE_PREFIX)}</p></div>"
    )


def render_aside(
    result: DocumentsResult,
    question: EssayQuestion,
    exps: dict[str, Experience],
    notes: QuestionNotes,
) -> None:
    """취재 수첩: 쓸 만한 소재와 회사 연결 포인트."""
    _html('<p class="jb-kicker">취재 수첩</p><h3>쓸 만한 소재</h3>')
    for warning in result.material_plan.duplicate_warnings:
        notice("warning", warning)
    no_fit = next(
        (n for n in result.material_plan.no_fit_questions if n.question_id == question.id), None
    )
    if notes.materials:
        _html("".join(_material(*m, exps) for m in notes.materials))
    elif no_fit:
        notice("info", f"쓸 만한 경험이 없습니다. 떠올려볼 질문: {no_fit.hint}")
    else:
        no_data(result.errors.get("match_materials") or "추천 소재가 없습니다.")
    _html("<h3>회사 연결 포인트</h3>")
    if not notes.hooks:
        st.caption("출처가 확인된 연결 포인트가 없습니다.")
        return
    _html(
        "".join(
            f'<p class="jb-hook">{_line(h.hook)}{sup_html(n, FOOTNOTE_PREFIX)}</p>'
            for h, n in notes.hooks
        )
    )
