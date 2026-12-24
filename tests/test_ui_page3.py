"""3면 면접 준비: 질문 지면·편집자 의견·면접 전 체크와 각주(가짜 LLM, 외부 호출 없음)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.interview.premise import PREMISE_NOTE_PREFIX
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.brief import JobBrief, RiskItem
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import InterviewQuestion, InterviewRelated, InterviewResult
from jobbrief.ui import state, tab_interview
from test_interview import REPORT, _brief, _full_set, _llm, _review_payload

EXPS = [
    Experience(id="exp-01", title="불량 예측", results=["정확도 87%"]),
    Experience(id="exp-02", title="물류 인턴"),
]
PLAN = Citation(source_type="business_report", title="사업 과제", ref="20260310000001:17:0")
HINT = "Ctrl+Enter를 누르면 글자 수가 갱신됩니다"


def page3_brief() -> JobBrief:
    direction = RiskItem(title="수율 확보", description="d", citations=[PLAN])
    return _brief().model_copy(update={"business_direction": [direction]})


def page3_result(set_id: str = "s1") -> InterviewResult:
    def question(number: int, category: str, text: str, **related) -> InterviewQuestion:
        return InterviewQuestion(
            id=f"iq-{number:02d}",
            category=category,
            question=text,
            intent=f"의도-{number}",
            good_answer_points=[f"요소-{number}"],
            related=InterviewRelated(**related),
        )

    return InterviewResult(
        brief_id="b1",
        set_id=set_id,
        questions=[
            question(1, "job", "수율 지표는?", experience_ids=["exp-01"], citations=[REPORT]),
            question(2, "job", "과적합은?"),
            question(
                3,
                "essay_based",
                "팀장 경험은?",
                experience_ids=["exp-02"],
                essay_question_ids=["q2"],
            ),
        ],
    )


def _tab_app() -> None:
    from jobbrief.ui.tab_interview import render_interview_tab

    render_interview_tab()


@pytest.fixture
def user_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "user"
    path.mkdir()
    monkeypatch.setattr(state, "user_dir", lambda: path)
    state.experience_store().save(EXPS)
    return path


def _app(monkeypatch: pytest.MonkeyPatch, llm: FakeLLMClient | None = None) -> AppTest:
    monkeypatch.setattr(tab_interview, "get_llm", lambda: llm or _llm(_review_payload()))
    at = AppTest.from_function(_tab_app, default_timeout=30)
    at.session_state["brief"] = page3_brief()
    at.run()
    assert not at.exception
    return at


@pytest.fixture
def page(user_dir: Path, monkeypatch: pytest.MonkeyPatch) -> AppTest:
    state.save_interview(page3_result(), EXPS)
    return _app(monkeypatch)


def _markdown(at: AppTest) -> str:
    return "\n".join(m.value for m in at.markdown)


def _captions(at: AppTest) -> list[str]:
    return [c.value for c in at.caption]


def _click(at: AppTest, label: str) -> None:
    next(b for b in at.button if b.label == label).click().run()
    assert not at.exception


def _answer_first(at: AppTest) -> None:
    _click(at, "이 질문에 답하기")
    at.text_area[0].set_value("수율 지표를 먼저 보고 원인을 좁혔습니다.").run()
    _click(at, "피드백 받기")


def test_premise_warning_sits_in_a_folded_detail_not_in_the_page_notes(
    user_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    warning = f"{PREMISE_NOTE_PREFIX}: iq-01"
    result = page3_result().model_copy(update={"notes": [warning, "다른 안내"]})
    state.save_interview(result, EXPS)

    at = _app(monkeypatch)

    [fold] = [e for e in at.expander if e.label == "상세: 질문 전제 확인"]
    assert not fold.proto.expanded  # 접혀 있다
    assert [c.value for c in fold.caption] == [warning]
    assert "참고: 다른 안내" in _captions(at)
    assert f"참고: {warning}" not in _captions(at)


def test_head_counts_questions_and_offers_categories(page: AppTest) -> None:
    md = _markdown(page)

    assert "가상 인터뷰" in md and "<h2>면접관이 물을 3가지, 미리 답해 보기</h2>" in md
    [category] = page.radio
    assert list(category.options) == ["전체 3", "직무 2", "자소서 기반 1"]
    category.set_value("essay_based").run()
    md = _markdown(page)
    assert "팀장 경험은?" in md and "수율 지표는?" not in md
    assert "질문 3 · 자소서 기반" in md  # 번호는 거르기 전 순서 그대로


def test_question_article_shows_reason_material_and_footnotes(page: AppTest) -> None:
    md = _markdown(page)

    assert "질문 1 · 직무 · 보통" in md and "문." in md
    assert "묻는 이유" in md and "의도-1" in md
    first = md.split("수율 지표는?")[1].split("과적합은?")[0]
    assert "답변 재료" in first and "불량 예측" in first and "정확도 87%" in first
    assert "연결된 경험이 없습니다" in md.split("과적합은?")[1].split("팀장 경험은?")[0]
    used = re.findall(r'href="#jb3-fn(\d+)"', md)
    assert used == ["1", "2", "3", "4", "5"] == re.findall(r'id="jb3-fn(\d+)"', md)
    sources = md[md.index('class="jb-sources"') :]
    for label in (
        "[사업보고서] 위험관리",
        "내 경험 DB 「불량 예측」",
        "공고 원문 · 자소서 문항 q2",
        "내 경험 DB 「물류 인턴」",
        "[사업보고서] 사업 과제",
    ):
        assert label in sources
    folds = [e for e in page.expander if e.label == "좋은 답변 요소"]
    assert len(folds) == 3 and not any(e.proto.expanded for e in folds)


def test_answer_box_sits_under_the_chosen_question(page: AppTest) -> None:
    assert not page.text_area

    _click(page, "이 질문에 답하기")

    assert "질문 1 · 직무 · 보통 · 연습 중" in _markdown(page)
    # '~'는 취소선이 되지 않게 이스케이프한다
    assert any("권장 300\\~525자" in c and "지금 0자" in c for c in _captions(page))
    assert HINT in _captions(page)
    page.text_area[0].set_value("가나다").run()
    assert any("지금 3자" in c for c in _captions(page))


def test_typed_answer_survives_a_category_change(page: AppTest) -> None:
    _click(page, "이 질문에 답하기")
    page.text_area[0].set_value("지우면 안 되는 답변").run()

    page.radio[0].set_value("essay_based").run()
    assert not page.text_area
    page.radio[0].set_value("all").run()

    assert page.text_area[0].value == "지우면 안 되는 답변"


def test_feedback_shows_four_scores_and_what_to_fix(page: AppTest) -> None:
    _answer_first(page)

    md = _markdown(page)
    assert "편집자 의견" in md and "고칠 점" in md
    assert [m.label for m in page.metric] == [
        "질문에 직접 답함",
        "구체성",
        "회사·직무 연결",
        "전달력",
    ]
    assert all(m.value.endswith("/ 5") for m in page.metric)
    labels = [e.label for e in page.expander]
    for label in ("점수 근거", "답변 구조 제안", "예상 꼬리 질문"):
        assert label in labels
    assert not any(e.proto.expanded for e in page.expander)


def test_practice_count_follows_the_current_question_set(
    page: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "3개 중 <strong>0개</strong> 연습" in _markdown(page)

    _answer_first(page)
    assert "3개 중 <strong>1개</strong> 연습" in _markdown(page)

    state.save_interview(page3_result("s2"), EXPS)  # 번호가 같은 새 세트
    assert "3개 중 <strong>0개</strong> 연습" in _markdown(_app(monkeypatch))


def test_memorize_list_has_company_tasks_and_weak_points_only(page: AppTest) -> None:
    md = _markdown(page)

    memo = md.split("꼭 외워 갈 것")[1].split('class="jb-sources"')[0]
    assert "회사가 밝힌 과제: 수율 확보" in memo
    assert memo.index("보완할 점: Tableau (부족)") < memo.index("보완할 점: 영어 회화 (일부)")
    assert "Python" not in memo and "대표 숫자" not in memo


def test_button_is_renamed_right_after_the_first_generation(
    user_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = _app(monkeypatch, _llm({"questions": _full_set()}))

    _click(at, "예상 질문 만들기")

    labels = [b.label for b in at.button]
    assert "예상 질문 다시 만들기" in labels and "예상 질문 만들기" not in labels
    assert "면접관이 물을 15가지" in _markdown(at)
