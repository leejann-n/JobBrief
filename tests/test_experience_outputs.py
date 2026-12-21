"""화면과 마크다운에 경험 ID가 남지 않는지(가짜 데이터, 외부 호출 없음)."""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.documents.render import render_documents
from jobbrief.documents.review import QUOTE_NOTE_PREFIX
from jobbrief.graph.render import render_markdown
from jobbrief.interview.render import render_questions
from jobbrief.schemas.brief import GapItem, JobBrief, KeyPoint, KeyPoints
from jobbrief.schemas.documents import DocumentsResult, EssayReview, MaterialPlan
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import AnswerReview
from jobbrief.ui import state
from jobbrief.ui.runner import BriefView
from test_documents import _review_payload as essay_review_payload
from test_interview import _review_payload
from test_ui_page1 import page1_view
from test_ui_page2 import QUESTION, page2_brief, page2_result
from test_ui_page3 import page3_brief, page3_result

EXPS = [
    Experience(id="exp-01", title="불량 예측 프로젝트"),
    Experience(id="exp-02", title="물류 인턴 개선"),
]
ID_RE = re.compile(r"exp-\d")


def view_with_ids() -> BriefView:
    """LLM 문장에 경험 ID가 섞인 1면."""
    view = page1_view()
    gap = view.gaps[0].model_copy(
        update={"reasoning": "exp-01의 결과", "suggestion": "exp-02를 다시 쓰기"}
    )
    point = KeyPoint(text="exp-02는 강점입니다", basis=["gap:Python"])
    return dataclasses.replace(
        view,
        gaps=[gap, *view.gaps[1:]],
        fit_summary="exp-01이 큰 강점",
        key_points=KeyPoints(fit=point),
    )


def _brief_with_ids() -> JobBrief:
    gap = GapItem(
        requirement="Python",
        strength="strong",
        evidence_experience_ids=["exp-01", "exp-02"],
        reasoning="exp-01의 결과",
        suggestion="exp-02를 다시 쓰기",
    )
    return page2_brief().model_copy(
        update={
            "gaps": [gap],
            "fit_summary": "exp-01이 큰 강점",
            "key_points": KeyPoints(fit=KeyPoint(text="exp-02는 강점", basis=["gap:Python"])),
            "data_availability": {"experiences": True},
        }
    )


def _documents_with_ids() -> DocumentsResult:
    result = page2_result()
    assignment = result.material_plan.assignments[0]
    primary = assignment.primary.model_copy(update={"reason": "exp-01이 가장 가깝습니다."})
    plan = MaterialPlan(
        assignments=[assignment.model_copy(update={"primary": primary})],
        duplicate_warnings=["exp-02를 두 문항에 썼습니다."],
    )
    return result.model_copy(update={"material_plan": plan})


@pytest.fixture
def user_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(state, "user_dir", lambda: tmp_path)
    state.experience_store().save(EXPS)
    return tmp_path


def _shown(at: AppTest) -> str:
    assert not at.exception
    elements = [*at.markdown, *at.caption]
    return "\n".join(str(e.value) for e in elements)


def _page1_app() -> None:
    import streamlit as st

    from jobbrief.ui import tab_analysis
    from test_experience_outputs import view_with_ids

    names = ("key", "company", "news", "risks", "gap", "sources")
    tab_analysis._draw_sections({name: st.empty() for name in names}, view_with_ids())


def test_page1_shows_titles_instead_of_ids(user_dir: Path) -> None:
    shown = _shown(AppTest.from_function(_page1_app, default_timeout=30).run())

    assert not ID_RE.search(shown)
    assert "「물류 인턴 개선」은 강점입니다" in shown  # 머리기사, 조사까지
    assert "「불량 예측 프로젝트」가 큰 강점" in shown  # 적합도 요약
    assert "근거 경험: 「불량 예측 프로젝트」" in shown
    assert "내 경험 DB 「불량 예측 프로젝트」" in shown  # 하단 출처


def _page2_app() -> None:
    from jobbrief.ui.tab_documents import render_documents_tab

    render_documents_tab()


def test_page2_shows_titles_instead_of_ids(user_dir: Path) -> None:
    brief = page2_brief()
    state.save_documents(_documents_with_ids(), [QUESTION], EXPS, brief)
    payload = {**essay_review_payload(), "strengths": ["exp-01의 수치가 좋습니다"]}
    review = EssayReview.model_validate(
        {
            **payload,
            "question_id": "q1",
            "char_count": {"with_spaces": 1, "without_spaces": 1},
        }
    )
    state.save_essay_review(brief.id, review, QUESTION)
    at = AppTest.from_function(_page2_app, default_timeout=30)
    at.session_state["brief"] = brief
    shown = _shown(at.run())

    assert not ID_RE.search(shown)
    assert "「불량 예측 프로젝트」가 가장 가깝습니다." in shown
    assert "「물류 인턴 개선」을 두 문항에" in shown
    assert "「불량 예측 프로젝트」의 수치" in shown  # 첨삭
    assert "내 경험 DB 「불량 예측 프로젝트」" in shown


def test_page2_hides_the_quote_removal_note_only(user_dir: Path) -> None:
    brief = page2_brief()
    state.save_documents(page2_result(), [QUESTION], EXPS, brief)
    notes = [f"{QUOTE_NOTE_PREFIX} 6곳의 따옴표를 제거했습니다.", "글자 수가 초과했습니다."]
    review = EssayReview.model_validate(
        {
            **essay_review_payload(),
            "question_id": "q1",
            "char_count": {"with_spaces": 1, "without_spaces": 1},
            "notes": notes,
        }
    )
    state.save_essay_review(brief.id, review, QUESTION)
    at = AppTest.from_function(_page2_app, default_timeout=30)
    at.session_state["brief"] = brief
    shown = _shown(at.run())

    assert "글자 수가 초과했습니다." in shown and "따옴표" not in shown
    saved = (user_dir / "documents" / f"{brief.id}.review-q1.md").read_text(encoding="utf-8")
    assert QUOTE_NOTE_PREFIX in saved  # 결과 파일에는 남긴다


def _page3_app() -> None:
    from jobbrief.ui.tab_interview import render_interview_tab

    render_interview_tab()


def test_page3_shows_titles_instead_of_ids(user_dir: Path) -> None:
    result = page3_result()
    first = result.questions[0].model_copy(update={"intent": "exp-01의 기여를 확인"})
    result = result.model_copy(update={"questions": [first, *result.questions[1:]]})
    state.save_interview(result, EXPS)
    payload = {**_review_payload(), "follow_ups": ["exp-02에서 맡은 일은?"]}
    stats = {
        "char_count": 10,
        "char_count_no_space": 9,
        "seconds_min": 2,
        "seconds_max": 2,
        "in_target_range": False,
    }
    review = AnswerReview.model_validate(
        {**payload, "question_id": "iq-01", "set_id": "s1", "stats": stats}
    )
    state.save_answer_review("b1", review, first, "s1")
    at = AppTest.from_function(_page3_app, default_timeout=30)
    at.session_state["brief"] = page3_brief()
    at.session_state[f"iq_b1_{result.set_id}"] = "iq-01"
    shown = _shown(at.run())

    assert not ID_RE.search(shown)
    assert "「불량 예측 프로젝트」의 기여" in shown and "「물류 인턴 개선」에서 맡은" in shown
    assert "내 경험 DB 「불량 예측 프로젝트」" in shown
    saved = next((user_dir / "interview").glob("b1.answer-iq-01-*.md"))
    assert not ID_RE.search(saved.read_text(encoding="utf-8"))  # 피드백 마크다운


def test_brief_markdown_has_no_ids() -> None:
    md = render_markdown(_brief_with_ids(), EXPS)

    assert not ID_RE.search(md)
    assert "| 「불량 예측 프로젝트」, 「물류 인턴 개선」 |" in md
    assert "「불량 예측 프로젝트」의 결과" in md and "「물류 인턴 개선」을 다시 쓰기" in md


def test_documents_and_question_markdown_have_no_ids() -> None:
    documents = render_documents(_documents_with_ids(), [QUESTION], EXPS, page2_brief())
    questions = render_questions(page3_result(), EXPS)

    assert not ID_RE.search(documents) and not ID_RE.search(questions)
    assert "- 추천: **불량 예측 프로젝트**" in documents
    assert "- 관련 경험: 「불량 예측 프로젝트」" in questions
