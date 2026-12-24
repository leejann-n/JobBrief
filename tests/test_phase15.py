"""Phase 15: 구조 제안 재요청(C4), 질문 전제 경고(J6), 금융업 부채비율 주석(U1), 접두어(U5).

사전 등록: `docs/EVALUATION.md` "Phase 15 사전 등록". LLM은 가짜 클라이언트만 쓴다.
"""

# ruff: noqa: F811  (가져온 픽스처를 인자로 다시 받는다)

from __future__ import annotations

from pathlib import Path

import pytest

from jobbrief.analysis.company import DEBT_RATIO_NOTE, debt_ratio_note
from jobbrief.graph.render import render_markdown
from jobbrief.interview.premise import unverified_premise
from jobbrief.interview.questions import generate_questions
from jobbrief.interview.render import render_questions
from jobbrief.interview.review import review_answer
from jobbrief.schemas.brief import KeyPoints
from jobbrief.schemas.company import CompanySnapshot, FinancialYear
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import InterviewQuestion, InterviewRelated, InterviewResult
from jobbrief.ui import headline, sections
from jobbrief.ui.runner import view_from_brief
from test_interview import EXPS, QUESTION, _brief, _full_set, _llm, _review_payload

ROOT = Path(__file__).resolve().parents[1]
LONG = ["저는 불량률을 12%에서 4%로 줄였습니다.", "그래서 좋은 결과를 냈습니다."]
SHORT = ["상황 한 줄", "행동과 수치", "결과와 회사 연결"]


# ── C4: 구조 제안 ──
def _bad(**over) -> dict:
    return _review_payload(structure_suggestion=LONG, **over)


def test_flagged_structure_is_requested_once_more_and_only_structure_is_replaced() -> None:
    second = _review_payload()
    second["scores"]["delivery"]["score"] = 5
    llm = _llm(_bad(), second)
    review = review_answer(QUESTION, "답변", _brief(), EXPS, llm=llm)
    assert len(llm.calls) == 2 and "[추가 지시]" in llm.calls[1][1]
    assert review.structure_suggestion == SHORT
    assert review.scores.delivery.score == 3  # 점수는 첫 응답 것
    assert not any("구조 제안" in n for n in review.notes)


def test_retry_that_is_no_better_keeps_the_first_and_its_warning() -> None:
    llm = _llm(_bad(), _bad())
    review = review_answer(QUESTION, "답변", _brief(), EXPS, llm=llm)
    assert len(llm.calls) == 2 and review.structure_suggestion == LONG
    assert any("구조 제안" in n for n in review.notes)


@pytest.mark.parametrize("second", [["{}", "{}"], None])
def test_failed_or_empty_retry_keeps_the_first(second: list[str] | None) -> None:
    llm = _llm(_bad(), _review_payload(structure_suggestion=[]))
    if second:
        llm._responses[1:] = second  # 검증 실패 두 번 → LLMOutputError
    review = review_answer(QUESTION, "답변", _brief(), EXPS, llm=llm)
    assert review.structure_suggestion == LONG


def test_clean_structure_is_not_requested_again() -> None:
    llm = _llm(_review_payload())
    review_answer(QUESTION, "답변", _brief(), EXPS, llm=llm)
    assert len(llm.calls) == 1


# ── J6: 전제 경고 ──
def _question(text: str, ids: list[str]) -> InterviewQuestion:
    related = InterviewRelated(experience_ids=ids)
    return InterviewQuestion(id="iq-01", category="behavioral", question=text, related=related)


RECORD = [Experience(id="exp-01", title="공정 불량 예측", actions=["XGBoost 모델을 만듦"])]


@pytest.mark.parametrize(
    ("text", "ids", "expected"),
    [
        ("XGBoost 모델을 만드셨는데 무엇이 어려웠나요", ["exp-01"], False),
        ("모델을 만드셨는데 무엇이 어려웠나요", [], True),  # (가) 연결 경험 없는 전제
        ("Tableau로 만든 화면을 설명해 주세요", ["exp-01"], True),  # (나) 기록에 없는 영문 낱말
        ("불량률을 40% 낮춘 방법은요", ["exp-01"], True),  # (나) 기록에 없는 숫자
        ("협업은 어떻게 하시겠어요", [], False),
    ],
)
def test_premise_rule(text: str, ids: list[str], expected: bool) -> None:
    assert unverified_premise(_question(text, ids), RECORD, _brief().posting) is expected


def test_posting_words_do_not_count_as_a_premise() -> None:
    q = _question("수율 1000자 문항과 도전 경험을 연결해 보시겠어요", [])
    assert not unverified_premise(q, RECORD, _brief().posting)


def test_generation_notes_flagged_question_ids_and_keeps_the_questions() -> None:
    raws = _full_set()
    raws[0]["question"] = "Tableau로 지표를 만드셨는데 어떻게 쓰셨나요"
    result = generate_questions(_brief(), EXPS, llm=_llm({"questions": raws}))
    assert len(result.questions) == 15
    note = next(n for n in result.notes if "전제" in n)
    assert "질문 1," in note and "iq-" not in note  # 화면 번호로 적는다
    markdown = render_questions(
        InterviewResult(brief_id="b1", questions=result.questions, notes=result.notes), EXPS
    )
    assert note in markdown and "iq-" not in markdown


def test_prompts_carry_the_registered_lines() -> None:
    for name, version, line in (
        (
            "answer_reviewer",
            2,
            "- structure_suggestion의 각 단계는 명사구 한 줄로 쓰고 80자를 넘기지 않습니다. "
            "완성된 문장으로 쓰지 않습니다.",
        ),
        (
            "question_generator",
            4,
            "- 질문의 전제(지원자가 한 일, 느끼거나 판단한 것, 수치)는 experiences에 적힌 것만 "
            "씁니다. 기록에 없으면 전제하지 말고 그런 경험이 있는지부터 묻습니다.",
        ),
    ):
        text = (ROOT / f"prompts/interview/{name}.md").read_text("utf-8")
        assert line in text.splitlines() and f"version: {version}" in text


# ── U1: 금융업 부채비율 ──
def _company(code: str, nii: int | None = None, debt: float | None = 900.0) -> CompanySnapshot:
    year = FinancialYear(year=2025, fs_div="CFS", debt_ratio=debt, net_interest_income=nii)
    profile = {"업종코드": code}
    return CompanySnapshot(corp_code="1", available=True, profile=profile, financials=[year])


@pytest.mark.parametrize(
    ("company", "noted"),
    [
        (_company("64121"), True),
        (_company("65110"), True),
        (_company("66199"), True),
        (_company("64992"), False),  # 일반 지주회사
        (_company("64992", nii=10), True),
        (_company("264"), False),
        (_company("64121", debt=None), False),
    ],
)
def test_debt_ratio_note_rule(company: CompanySnapshot, noted: bool) -> None:
    assert (debt_ratio_note(company) == DEBT_RATIO_NOTE) is noted


def _financial_brief():
    return _brief().model_copy(
        update={"company": _company("64121"), "data_availability": {"dart": True}}
    )


def test_note_is_on_screen_and_in_the_download(monkeypatch: pytest.MonkeyPatch) -> None:
    shown: list[str] = []
    monkeypatch.setattr(sections.st, "markdown", lambda body, **_: shown.append(body))
    sections.render_company(view_from_brief(_financial_brief()))
    assert DEBT_RATIO_NOTE in "".join(shown)
    md = render_markdown(_financial_brief())
    assert DEBT_RATIO_NOTE in md and "900.0%" in md  # 숫자는 그대로 둔다


# ── U5: "데이터 없음:" 접두어 ──
def _no_points_brief():
    return _brief().model_copy(
        update={
            "key_points": KeyPoints(company=None, fit=None, recent_issue=None),
            "data_availability": {"dart": True, "report": True},
        }
    )


def test_first_two_headline_columns_have_no_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    shown: list[str] = []
    monkeypatch.setattr(headline.st, "markdown", lambda body, **_: shown.append(body))
    headline.render_key_points(view_from_brief(_no_points_brief()))
    columns = "".join(shown).split('<div class="jb-point">')[1:]
    assert len(columns) == 3
    assert "데이터 없음" not in columns[0] + columns[1]
    assert "회사 정보가 없습니다." in columns[0]
    assert "데이터 없음: 갭 분석 결과가 없습니다." in columns[2]


def test_download_drops_the_same_prefix() -> None:
    md = render_markdown(_no_points_brief())
    assert "**회사 상황**: 회사 정보가 없습니다." in md
    assert "**면접에서 쓸 최근 이슈**: 근거가 되는" in md
    assert "**내 강점·약점**: 데이터 없음: 갭 분석 결과가 없습니다." in md
