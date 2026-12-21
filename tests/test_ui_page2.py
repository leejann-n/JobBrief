"""2면 서류 준비: 문항 해설·문단 설계·취재 수첩과 각주(외부 호출 없음)."""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.documents.context import COMPANY_TITLE
from jobbrief.documents.render import paragraph_target, render_documents
from jobbrief.graph.footnotes import title_sources
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.brief import JobBrief, RiskItem
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.company import CompanySnapshot
from jobbrief.schemas.documents import (
    CompanyHook,
    DocumentsResult,
    MaterialAssignment,
    MaterialChoice,
    MaterialPlan,
    Outline,
    OutlineParagraph,
    QuestionInterpretation,
)
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.news import DisclosureItem, NewsDigest
from jobbrief.schemas.posting import EssayQuestion, PostingAnalysis
from jobbrief.ui import state, tab_documents, theme
from test_documents import EXPS as DOC_EXPS
from test_documents import KEYS
from test_documents import _brief as documents_brief

QUESTION = EssayQuestion(id="q1", text="지원 동기를 쓰시오", char_limit=700)
EXPS = [
    Experience(id="exp-01", title="불량 예측", role="팀장", results=["정확도 87%"]),
    Experience(id="exp-02", title="물류 인턴"),
]


def _cite(title: str, chunk: int) -> Citation:
    return Citation(source_type="business_report", title=title, ref=f"20260310000001:{chunk}:0")


def page2_brief() -> JobBrief:
    return JobBrief(
        id="b2",
        created_at=datetime(2026, 12, 17),
        posting=PostingAnalysis(
            company_name="가상전자",
            job_title="공정 분석",
            responsibilities=[],
            requirements=[],
            essay_questions=[QUESTION],
        ),
        company=CompanySnapshot(
            corp_code="1", available=True, summary="요약", overview_citations=[_cite("개요", 3)]
        ),
        news=NewsDigest(
            disclosures=[
                DisclosureItem(
                    rcept_no="20261209000001",
                    report_nm="유상증자결정",
                    rcept_date=date(2026, 12, 9),
                )
            ],
            requested_days=90,
        ),
        risks=[RiskItem(title="가격 위험", description="d", citations=[_cite("위험", 42)])],
        business_direction=[
            RiskItem(title="수율 확보", description="d", citations=[_cite("과제", 17)])
        ],
    )


def page2_result() -> DocumentsResult:
    hooks = [
        CompanyHook(hook="수율 과제를 밝힘", source_title="수율 확보"),
        CompanyHook(hook="증자를 결정함", source_title="유상증자결정"),
        CompanyHook(hook="출처 없는 말", source_title="브리프에 없는 제목"),
    ]
    return DocumentsResult(
        brief_id="b2",
        interpretations=[
            QuestionInterpretation(
                question_id="q1",
                intent="직무를 이해하고 골랐는지 봅니다.",
                evaluated_competencies=["직무 이해"],
                what_good_answers_show=["직무 선택의 근거"],
                pitfalls=["회사 칭찬만 쓰기"],
                company_hooks=hooks,
            )
        ],
        material_plan=MaterialPlan(
            assignments=[
                MaterialAssignment(
                    question_id="q1",
                    primary=MaterialChoice(experience_id="exp-01", reason="가장 가깝습니다."),
                    secondary=MaterialChoice(
                        experience_id="exp-02", reason="협업 근거입니다.", angle="협업"
                    ),
                )
            ]
        ),
        outlines=[
            Outline(
                question_id="q1",
                paragraphs=[
                    OutlineParagraph(role="결론", memo=["한 문장"], ratio=40),
                    OutlineParagraph(role="경험", memo=["역할", "결과"], ratio=35),
                    OutlineParagraph(role="목표", memo=["계획"], ratio=25),
                ],
            )
        ],
    )


def _page2_app() -> None:
    from jobbrief.ui.tab_documents import render_documents_tab

    render_documents_tab()


@pytest.fixture
def user_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "user"
    path.mkdir()
    monkeypatch.setattr(state, "user_dir", lambda: path)
    return path


@pytest.fixture
def page(user_dir: Path) -> AppTest:
    brief = page2_brief()
    state.save_documents(page2_result(), [QUESTION], EXPS, brief)
    state.experience_store().save(EXPS)
    at = AppTest.from_function(_page2_app, default_timeout=30)
    at.session_state["brief"] = brief
    at.run()
    assert not at.exception
    return at


def _markdown(at: AppTest) -> str:
    return "\n".join(m.value for m in at.markdown)


def _fold(at: AppTest, label: str) -> str:
    [fold] = [e for e in at.expander if e.label == label]
    assert fold.proto.expanded is False
    return "\n".join(m.value for m in fold.markdown)


def test_explanation_has_fixed_title_lead_and_two_boxes(page: AppTest) -> None:
    md = _markdown(page)

    assert "문항 해설" in md and "<h2>이 문항이 묻는 것</h2>" in md
    assert "직무를 이해하고 골랐는지 봅니다." in md and "지원 동기를 쓰시오" in md
    boxes = ("좋은 답변이 보여 줄 것", "직무 선택의 근거")
    for text in (*boxes, "피해야 할 함정", "회사 칭찬만 쓰기"):
        assert text in md
    assert "직무 이해" in _fold(page, "평가 역량")


def test_footnotes_match_the_source_list_and_replace_parentheses(page: AppTest) -> None:
    md = _markdown(page)

    used = re.findall(r'href="#jb2-fn(\d+)"', md)
    listed = re.findall(r'id="jb2-fn(\d+)"', md)
    # 읽는 순서: 해설 → 소재 2건 → 회사 연결 2건
    assert used == ["1", "2", "3", "4", "5"] == listed
    sources = md[md.index('class="jb-sources"') :]
    for label in (
        "공고 원문 · 자소서 문항 q1",
        "내 경험 DB 「불량 예측」",
        "내 경험 DB 「물류 인턴」",
        "[사업보고서] 과제",
        "[공시] 유상증자결정",
    ):
        assert label in sources
    assert "(출처:" not in md


def test_hook_without_a_source_is_removed(page: AppTest) -> None:
    md = _markdown(page)

    assert "수율 과제를 밝힘" in md and "증자를 결정함" in md
    assert "출처 없는 말" not in md


def test_outline_shows_suggested_length_rounded_to_ten(page: AppTest) -> None:
    md = _markdown(page)

    # 700자의 40·35·25% = 280, 245, 175
    for text in ("약 280자", "약 250자", "약 180자", "역할 · 결과"):
        assert text in md
    assert "본문은 직접 쓰세요" in md


def test_outline_without_limit_keeps_percent() -> None:
    assert paragraph_target(40, None) == "권장 40%"


def test_notebook_tags_first_and_second_material(page: AppTest) -> None:
    md = _markdown(page)

    assert "취재 수첩" in md and "쓸 만한 소재" in md
    first = md.split("불량 예측")[1].split("물류 인턴")[0]
    assert '<span class="jb-tag">추천</span>' in first
    assert "팀장 · 정확도 87%" in first and "가장 가깝습니다." in first
    second = md.split("물류 인턴")[1]
    assert '<span class="jb-tag jb-second">보조</span>' in second
    assert "강조: 협업" in second


def test_hook_titles_resolve_to_brief_sources() -> None:
    brief = page2_brief()

    def labels(title: str) -> list[str]:
        return [n.label for n in title_sources(brief, title)]

    assert labels("가격 위험") == ["[사업보고서] 위험"]
    assert labels("수율 확보") == ["[사업보고서] 과제"]
    assert labels(COMPANY_TITLE)[0] == "[사업보고서] 개요"
    assert labels("유상증자결정") == ["[공시] 유상증자결정 (2026-12-09)"]
    assert labels("없는 제목") == []


def test_small_texts_and_question_buttons_beat_streamlit_styles() -> None:
    md_box = '[data-testid="stMarkdownContainer"]'
    # Streamlit의 p 글자 크기는 클래스 하나짜리 규칙을 이긴다
    for name in ("jb-note", "jb-hook"):
        assert f"{md_box} .{name}{{" in theme.CSS
    # 라디오 점은 label 안 두 번째 단계에 있다
    assert f"label>div>div:not({md_box}){{display:none}}" in theme.CSS


def test_markdown_uses_footnotes_like_page_one() -> None:
    md = render_documents(page2_result(), [QUESTION], EXPS, page2_brief())

    assert "- 출제 의도: 직무를 이해하고 골랐는지 봅니다.[^1]" in md
    assert "- 회사 연결: 수율 과제를 밝힘[^4]" in md
    assert "(출처:" not in md and "출처 없는 말" not in md
    assert "## 출처" in md and "[^1]: 공고 원문 · 자소서 문항 q1" in md
    assert "[^5]: [공시] 유상증자결정 (2026-12-09) — https://dart.fss.or.kr/" in md


def test_button_is_renamed_right_after_the_first_generation(
    user_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tab_documents, "get_llm", lambda: FakeLLMClient(KEYS))
    state.experience_store().save(DOC_EXPS)
    at = AppTest.from_function(_page2_app, default_timeout=30)
    at.session_state["brief"] = documents_brief()
    at.run()

    next(b for b in at.button if b.label == "서류 준비 만들기").click().run()

    assert not at.exception
    labels = [b.label for b in at.button]
    assert "서류 준비 다시 만들기" in labels and "서류 준비 만들기" not in labels
    assert "문항 해설" in _markdown(at)


def test_markdown_shows_the_same_paragraph_length_as_the_screen() -> None:
    md = render_documents(page2_result(), [QUESTION], EXPS, page2_brief())

    for text in ("**결론** (약 280자)", "**경험** (약 250자)", "**목표** (약 180자)"):
        assert text in md


def test_draft_box_tells_how_to_refresh_the_count(page: AppTest) -> None:
    assert "Ctrl+Enter를 누르면 글자 수가 갱신됩니다" in [c.value for c in page.caption]
