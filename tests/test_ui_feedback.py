"""질문을 다시 만들면 옛 답변 피드백이 새 질문에 붙지 않는다(가짜 LLM, 외부 호출 없음)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.llm.fake import FakeLLMClient
from jobbrief.ui import state, tab_interview
from test_interview import _brief, _full_set, _llm, _review_payload


def _tab_app() -> None:
    from jobbrief.ui.tab_interview import render_interview_tab

    render_interview_tab()


def _second_set() -> list[dict]:
    """번호는 같고 문장이 다른 새 질문 세트."""
    return [{**q, "question": f"{q['question']} (다시)"} for q in _full_set()]


@pytest.fixture
def user_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "user"
    path.mkdir()
    monkeypatch.setattr(state, "user_dir", lambda: path)
    return path


def _app(monkeypatch: pytest.MonkeyPatch, llm: FakeLLMClient) -> AppTest:
    monkeypatch.setattr(tab_interview, "get_llm", lambda: llm)
    at = AppTest.from_function(_tab_app, default_timeout=30)
    at.session_state["brief"] = _brief()
    return at.run()


def _click(at: AppTest, label: str) -> None:
    next(b for b in at.button if b.label == label).click().run()
    assert not at.exception


def _answer_first_question(at: AppTest) -> None:
    _click(at, "이 질문에 답하기")
    at.text_area[0].set_value("수율 지표를 먼저 보고 원인을 좁혔습니다.").run()
    _click(at, "피드백 받기")


def test_feedback_of_the_old_set_is_not_shown_on_new_questions(
    user_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = _llm({"questions": _full_set()}, _review_payload(), {"questions": _second_set()})
    at = _app(monkeypatch, llm)
    _click(at, "예상 질문 만들기")
    _answer_first_question(at)
    assert at.metric  # 방금 받은 피드백
    saved = {p: p.read_bytes() for p in (user_dir / "interview").glob("b1.answer-*.json")}
    assert saved

    _click(at, "예상 질문 다시 만들기")
    _click(at, "이 질문에 답하기")

    assert not at.metric
    assert at.text_area[0].value == ""  # 옛 질문에 쓴 답변도 따라오지 않는다
    assert {p: p.read_bytes() for p in saved} == saved  # 옛 파일은 지우거나 고치지 않는다


def test_feedback_without_set_id_is_treated_as_an_old_set(
    user_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = _llm({"questions": _full_set()}, _review_payload(), _review_payload())
    at = _app(monkeypatch, llm)
    _click(at, "예상 질문 만들기")
    _answer_first_question(at)
    folder = user_dir / "interview"
    # 세트 ID가 생기기 전의 파일 모양으로 되돌린다
    [review_path] = folder.glob("b1.answer-iq-01*.json")
    review = json.loads(review_path.read_text("utf-8"))
    review.pop("set_id", None)
    review_path.unlink()
    legacy = folder / "b1.answer-iq-01.json"
    legacy.write_text(json.dumps(review, ensure_ascii=False), "utf-8")
    result_path = folder / "b1.interview.json"
    result = json.loads(result_path.read_text("utf-8"))
    result.pop("set_id", None)
    result_path.write_text(json.dumps(result, ensure_ascii=False), "utf-8")
    original = legacy.read_bytes()

    at = AppTest.from_function(_tab_app, default_timeout=30)
    at.session_state["brief"] = _brief()
    at.run()
    _click(at, "이 질문에 답하기")
    assert not at.metric

    at.text_area[0].set_value("다시 답합니다.").run()
    _click(at, "피드백 받기")
    assert at.metric  # 세트 ID 없는 질문 세트에서도 새 피드백은 보인다
    assert legacy.read_bytes() == original


def test_each_generation_gets_its_own_set_id(
    user_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = _llm({"questions": _full_set()}, {"questions": _second_set()})
    at = _app(monkeypatch, llm)
    path = user_dir / "interview" / "b1.interview.json"

    _click(at, "예상 질문 만들기")
    first = json.loads(path.read_text("utf-8"))["set_id"]
    _click(at, "예상 질문 다시 만들기")
    second = json.loads(path.read_text("utf-8"))["set_id"]

    assert first and second and first != second
