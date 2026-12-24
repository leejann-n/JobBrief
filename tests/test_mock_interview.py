"""모의 면접(Phase 13) 무료 테스트: 질문 선택, 코드 검사 C1~C5, 세션 보호, 이어하기, 기록 저장.

가짜 LLM만 쓰고 외부 호출은 없다. 평가(E9) 사전 등록의 코드 규칙이 여기서 먼저 검증된다.
"""

from __future__ import annotations

import statistics
from pathlib import Path
from typing import Any

import pytest

from jobbrief.interview.mock import MAX_ANSWER_CHARS, MOCK_EFFORT, MockSession
from jobbrief.interview.mock_checks import (
    count_sentences,
    follow_up_cap_violations,
    follow_up_violations,
    prepared_question_violations,
    structure_warnings,
    utterance_violations,
)
from jobbrief.interview.mock_select import select_questions
from jobbrief.interview.mock_store import latest_record, record_path, save_record
from jobbrief.interview.review import review_answer
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.interview import InterviewQuestion, MockRecord, MockTurn
from test_interview import EXPS, QUESTION, _brief, _llm, _move, _questions, _review_payload


def _q(number: int, category: str) -> InterviewQuestion:
    return InterviewQuestion(id=f"iq-{number:02d}", category=category, question=f"질문 {number}")


# ── D2: 질문 선택 ──
def test_select_takes_one_per_category_then_wraps_in_set_order() -> None:
    questions = [
        _q(1, "job"),
        _q(2, "job"),
        _q(3, "behavioral"),
        _q(4, "company_issue"),
        _q(5, "essay_based"),
        _q(6, "gap_probe"),
        _q(7, "behavioral"),
    ]
    picked = select_questions(questions, 5)
    assert [q.id for q in picked] == ["iq-01", "iq-03", "iq-04", "iq-05", "iq-06"]  # 분류마다 1개
    wrapped = [q.id for q in select_questions(questions, 6)]  # 2바퀴째는 직무 질문부터
    assert wrapped == ["iq-01", "iq-02", "iq-03", "iq-04", "iq-05", "iq-06"]
    assert select_questions(questions, 5) == picked  # 입력이 같으면 결과도 같다


def test_select_returns_all_when_fewer_and_rejects_zero() -> None:
    questions = [_q(1, "job"), _q(2, "behavioral")]
    assert select_questions(questions, 5) == questions
    with pytest.raises(ValueError):
        select_questions(questions, 0)


# ── C3: 꼬리 질문 발화 형태 ──
def test_utterance_rules_accept_a_plain_follow_up() -> None:
    assert utterance_violations("그때 수치로는 얼마나 개선됐는지 말씀해 주시겠어요?") == []
    assert utterance_violations("본인이 맡은 역할을 구체적으로 설명해 주세요.") == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("좋은 답변입니다. 그럼 수치는 어떻게 되나요?", "평가어"),
        ("역할은 팀장이었고 성과는 20%였습니다.", "질문·요청 형태가 아님"),
        ("가" * 151 + "?", "길이"),
        ("첫째 설명해 주세요. 둘째 말씀해 주세요. 셋째는요.", "문장 3개"),
        ("무엇을 했나요? 결과는 어땠나요?", "물음표 2개"),
        ("점수를 매기자면 어떻게 생각하세요?", "점수"),
    ],
)
def test_utterance_rules_flag_violations(text: str, expected: str) -> None:
    assert any(expected in p for p in utterance_violations(text))


def test_sentence_count_ignores_decimal_points() -> None:
    assert count_sentences("성장률이 3.5%였다고 하셨는데 근거는 무엇인가요?") == 1
    assert count_sentences("") == 0


# ── C1·C2·C3: 대화 전체 검사 ──
def test_follow_up_cap_and_prepared_question_checks_on_a_transcript() -> None:
    qs = _questions()
    turns = [
        MockTurn(speaker="interviewer", text=qs[0].question, question_id="iq-01", kind="question"),
        MockTurn(speaker="candidate", text="답", question_id="iq-01", kind="answer"),
        MockTurn(speaker="interviewer", text="꼬리1?", question_id="iq-01", kind="follow_up"),
        MockTurn(speaker="interviewer", text="꼬리2?", question_id="iq-01", kind="follow_up"),
        MockTurn(speaker="interviewer", text="꼬리3?", question_id="iq-01", kind="follow_up"),
        MockTurn(speaker="interviewer", text="바꾼 문장", question_id="iq-02", kind="question"),
    ]
    assert follow_up_cap_violations(turns, 2) == ["iq-01"]
    assert follow_up_cap_violations(turns[:4], 2) == []
    assert prepared_question_violations(turns, qs) == ["iq-02"]
    assert follow_up_violations(turns) == {}  # 짧은 질문형 꼬리 질문은 위반이 아니다
    bad = MockTurn(speaker="interviewer", text="좋습니다.", question_id="iq-02", kind="follow_up")
    found = follow_up_violations([*turns, bad])
    assert list(found) == ["iq-02#1"]
    assert any("평가어" in p for p in found["iq-02#1"])


def test_real_session_never_breaks_c1_and_c2() -> None:
    llm = _llm(*[_move("follow_up", f"꼬리 {i}를 말씀해 주세요.") for i in range(1, 6)])
    session = MockSession(_brief(), _questions(), llm=llm)
    session.start()
    for _ in range(5):
        if session.answer("답") is None:
            break
    assert follow_up_cap_violations(session.turns, session.max_follow_ups) == []
    assert prepared_question_violations(session.turns, session.questions) == []


# ── C4: 구조 제안 경고 ──
def test_structure_warnings_flag_sentence_like_steps() -> None:
    bad = _review_payload(
        structure_suggestion=["저는 불량률을 12%에서 4%로 줄였습니다.", "했습니다."]
    )
    llm = _llm(bad, bad)  # 재요청에도 그대로면 경고가 남는다
    review = review_answer(QUESTION, "답변", _brief(), EXPS, llm=llm)
    assert structure_warnings(review)
    ok = review_answer(QUESTION, "답변", _brief(), EXPS, llm=_llm(_review_payload()))
    assert structure_warnings(ok) == []


# ── 세션 보호 ──
class _Spy(FakeLLMClient):
    """complete_json에 넘어온 키워드 인자를 기록한다."""

    def __init__(self, responses: list[str]) -> None:
        super().__init__(responses)
        self.kw: list[dict[str, Any]] = []

    def complete_json(self, system, user, schema, **kw):  # type: ignore[no-untyped-def]
        self.kw.append(kw)
        return super().complete_json(system, user, schema, **kw)


def test_interviewer_is_called_with_medium_effort_by_default() -> None:
    import json

    llm = _Spy([json.dumps(_move("next_question"))])
    session = MockSession(_brief(), _questions(), llm=llm)
    session.start()
    session.answer("답")
    assert MOCK_EFFORT == "medium" and llm.kw[0]["effort"] == "medium"


def test_prompt_no_longer_claims_brief_facts_and_limits_follow_ups_to_the_last_answer() -> None:
    llm = _llm(_move("next_question"))
    session = MockSession(_brief(), _questions(), llm=llm)
    session.start()
    session.answer("답")
    system = llm.calls[0][0]
    assert "브리프에 있는 사실" not in system
    assert "직전 답변에 나온 내용만" in system


def test_too_long_or_empty_answer_leaves_the_session_untouched() -> None:
    session = MockSession(_brief(), _questions(), llm=_llm(_move("next_question")))
    session.start()
    for bad in ("   ", "가" * (MAX_ANSWER_CHARS + 1)):
        with pytest.raises(ValueError):
            session.answer(bad)
    assert [t.kind for t in session.turns] == ["question"]


def test_failed_interviewer_call_drops_the_answer_so_it_can_be_resent() -> None:
    class _Flaky(FakeLLMClient):
        def __init__(self, responses: list[str]) -> None:
            super().__init__(responses)
            self.fail_next = True

        def complete_json(self, system, user, schema, **kw):  # type: ignore[no-untyped-def]
            if self.fail_next:
                self.fail_next = False
                raise RuntimeError("일시 오류")
            return super().complete_json(system, user, schema, **kw)

    import json

    llm = _Flaky([json.dumps(_move("follow_up", "더 말씀해 주세요."))])
    session = MockSession(_brief(), _questions(), llm=llm)
    session.start()
    with pytest.raises(RuntimeError):
        session.answer("내 답변")
    assert [t.kind for t in session.turns] == ["question"]  # 답변이 남지 않았다
    assert session.answer("내 답변").kind == "follow_up"  # 같은 답변을 다시 보낸다
    assert [t.kind for t in session.turns].count("answer") == 1


# ── 이어하기와 기록 ──
def test_resume_restores_position_and_follow_up_count() -> None:
    first = MockSession(
        _brief(), _questions(), llm=_llm(_move("follow_up", "하나 더 말씀해 주세요."))
    )
    first.start()
    first.answer("답1")
    record = first.to_record(set_id="s1")
    assert record.question_ids == ["iq-01", "iq-02"] and not record.finished

    again = MockSession.resume(
        _brief(),
        _questions(),
        record,
        llm=_llm(
            _move("follow_up", "둘 더 말씀해 주세요."), _move("follow_up", "셋 더 말씀해 주세요.")
        ),
    )
    assert again.current.id == "iq-01" and again.created_at == record.created_at
    assert again.answer("답2").kind == "follow_up"  # 이 질문의 두 번째 꼬리 질문까지는 허용
    third = again.answer("답3")  # 상한(2회)에 이미 도달 → 다음 준비 질문
    assert third.kind == "question" and third.text == "준비 질문 2"


def test_resume_rejects_a_record_for_other_questions() -> None:
    record = MockRecord(
        brief_id="b1",
        turns=[MockTurn(speaker="interviewer", text="x", question_id="iq-99", kind="question")],
    )
    with pytest.raises(ValueError):
        MockSession.resume(_brief(), _questions(), record, llm=_llm())


def test_record_roundtrip_overwrites_per_session_and_picks_the_newest(tmp_path: Path) -> None:
    session = MockSession(_brief(), _questions(), llm=_llm(_move("end")))
    session.start()
    folder = tmp_path / "interview"
    path = save_record(folder, session.to_record(set_id="s1"))
    session.answer("답")
    assert save_record(folder, session.to_record(set_id="s1")) == path  # 같은 판은 같은 파일
    loaded = latest_record(folder, "b1")
    assert loaded is not None and loaded.finished and [t.kind for t in loaded.turns][-1] == "answer"

    newer = loaded.model_copy(update={"created_at": loaded.created_at.replace(year=2099)})
    save_record(folder, newer)
    assert latest_record(folder, "b1").created_at.year == 2099  # type: ignore[union-attr]
    assert record_path(folder, newer).name.startswith("b1.mock-2099")


def test_latest_record_skips_unreadable_files_and_never_creates_the_folder(tmp_path: Path) -> None:
    folder = tmp_path / "missing"
    assert latest_record(folder, "b1") is None and not folder.exists()
    folder.mkdir()
    (folder / "b1.mock-29990101-000000.json").write_text("{깨짐", "utf-8")
    assert latest_record(folder, "b1") is None


# ── C5: 요약 집계 ──
def test_summary_matches_independent_recomputation() -> None:
    def scores(*values: int) -> dict:
        axes = ("answers_question", "specificity", "company_link", "delivery")
        return {k: {"score": v, "reason": "r"} for k, v in zip(axes, values, strict=True)}

    first = _review_payload(scores=scores(2, 3, 4, 5))
    second = _review_payload(
        scores=scores(4, 3, 2, 5),
        improvements=[
            {"problem": "p1", "how_to_fix": "f"},
            {"problem": "p3", "how_to_fix": "f"},
        ],
    )
    llm = _llm(_move("next_question"), _move("end"), first, second)
    session = MockSession(_brief(), _questions(), llm=llm)
    session.start()
    session.answer("답1")
    assert session.answer("답2") is None
    summary = session.summarize(EXPS)

    for axis in ("answers_question", "specificity", "company_link", "delivery"):
        expected = round(statistics.mean(getattr(r.scores, axis).score for r in summary.reviews), 2)
        assert summary.average_scores[axis] == expected
    assert summary.average_scores == {
        "answers_question": 3.0,
        "specificity": 3.0,
        "company_link": 3.0,
        "delivery": 5.0,
    }
    assert summary.weakest_axis == "answers_question"  # 동률이면 먼저 나온 축
    assert summary.common_improvements == ["p1"]
    assert summary.answered == 2 and summary.follow_ups_asked == 0
