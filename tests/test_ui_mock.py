"""3면 '모의 면접': 진행·종료 요약·이어하기·실패 처리·데모 다시 보기(가짜 LLM, 외부 호출 없음)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.interview.mock_store import latest_record, save_record
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.interview import MockRecord, MockSummary, MockTurn
from jobbrief.ui import state, tab_mock
from test_interview import _move, _review_payload
from test_ui_page3 import EXPS, _tab_app, page3_brief, page3_result


@pytest.fixture
def user_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "user"
    path.mkdir()
    monkeypatch.setattr(state, "user_dir", lambda: path)
    state.experience_store().save(EXPS)
    return path


def _llm(*payloads: dict) -> FakeLLMClient:
    return FakeLLMClient([json.dumps(p, ensure_ascii=False) for p in payloads])


def _app(monkeypatch: pytest.MonkeyPatch, llm: FakeLLMClient | None = None) -> AppTest:
    monkeypatch.setattr(tab_mock, "get_llm", lambda: llm)
    at = AppTest.from_function(_tab_app, default_timeout=30)
    at.session_state["brief"] = page3_brief()
    at.run()
    assert not at.exception
    return _open_mock(at)


def _open_mock(at: AppTest) -> AppTest:
    """3면의 연습 방식 버튼에서 '모의 면접'을 고른다."""
    assert at.segmented_control[0].value == "질문별 연습"  # 기본은 질문별 연습
    at.segmented_control[0].set_value("모의 면접").run()
    assert not at.exception
    return at


def _click(at: AppTest, label: str) -> None:
    next(b for b in at.button if b.label == label).click().run()
    assert not at.exception


def _bubbles(at: AppTest) -> list[str]:
    return [" ".join(m.value for m in c.markdown) for c in at.chat_message]


def _md(at: AppTest) -> str:
    return "\n".join(m.value for m in at.markdown)


def _record(*, finished: bool, summary: MockSummary | None = None) -> MockRecord:
    turns = [
        MockTurn(speaker="interviewer", text="수율 지표는?", question_id="iq-01", kind="question"),
        MockTurn(
            speaker="candidate", text="원인을 좁혔습니다.", question_id="iq-01", kind="answer"
        ),
        MockTurn(speaker="interviewer", text="수치는요?", question_id="iq-01", kind="follow_up"),
    ]
    if finished:
        turns.append(
            MockTurn(speaker="candidate", text="12%였습니다.", question_id="iq-01", kind="answer")
        )
    return MockRecord(
        brief_id="b1",
        set_id="s1",
        question_ids=["iq-01", "iq-02", "iq-03"],
        turns=turns,
        finished=finished,
        summary=summary,
    )


def _summary() -> MockSummary:
    from jobbrief.interview.mock import MockSession
    from test_interview import _brief, _questions

    llm = _llm(_move("end"), _review_payload())
    session = MockSession(_brief(), _questions()[:1], llm=llm)
    session.start()
    session.answer("가상 답변")
    return session.summarize(EXPS)


def test_full_session_asks_follow_up_then_shows_summary_and_saves(
    user_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state.save_interview(page3_result("s1"), EXPS)
    llm = _llm(_move("follow_up", "수치로는 얼마였나요?"), _move("end"), _review_payload())
    at = _app(monkeypatch, llm)
    assert not at.chat_input  # 시작 전에는 입력창이 없다
    _click(at, "모의 면접 시작")
    assert _bubbles(at) == ["수율 지표는?"] and at.chat_input[0].disabled is False
    at.chat_input[0].set_value("원인을 좁혔습니다.").run()
    assert not at.exception
    assert _bubbles(at)[-2:] == ["원인을 좁혔습니다.", "수치로는 얼마였나요?"]
    assert "꼬리 질문" in [c.value for c in at.chat_message[-1].caption]
    assert "면접 종료" not in _md(at)  # 면접 중에는 피드백이 없다
    assert len(llm.calls) == 1

    at.chat_input[0].set_value("12%였습니다.").run()
    assert not at.exception
    md = _md(at)
    assert "면접 종료 · 종합 의견" in md and "편집자 의견" in md and "수율 지표는?" in md
    assert "answers_question" not in md and not at.chat_input
    saved = latest_record(user_dir / "interview", "b1")
    assert saved is not None and saved.finished and saved.summary is not None
    assert saved.set_id == "s1" and saved.summary.answered == 1


def test_interviewer_failure_keeps_the_session_and_lets_user_resend(
    user_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state.save_interview(page3_result("s1"), EXPS)
    at = _app(monkeypatch, _llm())  # 응답이 없어 첫 호출이 실패한다
    _click(at, "모의 면접 시작")
    at.chat_input[0].set_value("답변").run()
    assert not at.exception
    assert "면접관의 응답을 받지 못했습니다" in _md(at)
    assert _bubbles(at) == ["수율 지표는?"]  # 보낸 답변은 대화에 남지 않는다
    saved = latest_record(user_dir / "interview", "b1")
    assert saved is not None and [t.kind for t in saved.turns] == ["question"]


def test_unfinished_record_can_be_resumed(user_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state.save_interview(page3_result("s1"), EXPS)
    save_record(user_dir / "interview", _record(finished=False))
    at = _app(monkeypatch, _llm(_move("next_question")))
    assert any(b.label == "이어서 하기" for b in at.button)
    _click(at, "이어서 하기")
    assert _bubbles(at) == ["수율 지표는?", "원인을 좁혔습니다.", "수치는요?"]
    at.chat_input[0].set_value("12%였습니다.").run()
    assert not at.exception
    assert _bubbles(at)[-1] == "과적합은?"  # 이어서 한 답변 뒤 다음 준비 질문


def test_finished_record_is_listed_as_the_last_session(
    user_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state.save_interview(page3_result("s1"), EXPS)
    save_record(user_dir / "interview", _record(finished=True, summary=_summary()))
    at = _app(monkeypatch, _llm())
    assert "지난 모의 면접" in _md(at) and "종합 의견" in _md(at)
    assert not any(b.label == "이어서 하기" for b in at.button)


def test_without_questions_the_tab_points_to_the_practice_tab(
    user_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = _app(monkeypatch)
    assert any("먼저 '질문별 연습'에서 예상 질문을 만들어 주세요." in c.value for c in at.caption)
    assert not any(b.label == "모의 면접 시작" for b in at.button)


def test_demo_replays_a_saved_session_one_utterance_at_a_time(
    user_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_record(user_dir / "interview", _record(finished=True, summary=_summary()))
    monkeypatch.setattr(tab_mock, "is_demo", lambda: True)

    def _boom() -> None:
        raise AssertionError("데모에서는 LLM을 만들면 안 됩니다")

    monkeypatch.setattr(tab_mock, "get_llm", _boom)
    at = AppTest.from_function(_tab_app, default_timeout=30)
    at.session_state["brief"] = page3_brief()
    at.run()
    assert not at.exception
    _open_mock(at)
    assert _bubbles(at) == ["수율 지표는?"] and "편집자 의견" not in _md(at)
    assert at.chat_input[0].disabled is True
    assert not any(b.label == "모의 면접 시작" for b in at.button)
    for expected in (2, 3, 4):
        _click(at, "다음 발화 보기")
        assert len(_bubbles(at)) == expected
    assert "종합 의견" in _md(at) and "편집자 의견" in _md(at)
    assert not any(b.label == "다음 발화 보기" for b in at.button)
    _click(at, "처음부터 다시 보기")
    assert len(_bubbles(at)) == 1
