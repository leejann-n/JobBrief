"""화면 표기 다듬기: 제호 크기, 인용 원문, 마감, 옛 브리프 안내, 출처 목록(외부 호출 없음)."""

from __future__ import annotations

import dataclasses
import re
from datetime import datetime
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.analysis.news_policy import strip_news
from jobbrief.graph.render import deadline_text, render_markdown
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.citation import SourceNote
from jobbrief.schemas.company import CompanySnapshot
from jobbrief.schemas.documents import EssayReview
from jobbrief.schemas.interview import AnswerReview
from jobbrief.schemas.news import NewsDigest, NewsTopic
from jobbrief.schemas.posting import PostingAnalysis
from jobbrief.ui import state, theme
from jobbrief.ui.components import excerpt
from jobbrief.ui.masthead import d_day_label
from jobbrief.ui.page_notes import sources_html
from jobbrief.ui.runner import BriefView, view_from_brief
from test_documents import _review_payload as essay_review_payload
from test_interview import _review_payload
from test_ui_page1 import page1_view
from test_ui_page2 import QUESTION, page2_brief, page2_result
from test_ui_page3 import page3_brief, page3_result

OLD_NOTICE = "이전 버전 브리프라 핵심 요약이 없습니다. 다시 만들면 생깁니다."


def test_masthead_title_shrinks_with_its_column_and_stays_on_one_line() -> None:
    name = theme.CSS.split(".jb-name{")[1].split("}")[0]
    title = theme.CSS.split(".jb-name h1{")[1].split("}")[0]

    assert "container-type:inline-size" in name
    assert "font-size:clamp(" in title and "cqi" in title and "60px)" in title
    assert "white-space:nowrap" in title


def test_korean_words_are_not_split_across_lines() -> None:
    selectors, body = next(
        rule.split("{", 1) for rule in theme.CSS.split("}") if "keep-all" in rule
    )

    # Streamlit이 p와 제목 감싸개에 break-word를 직접 걸어 상속만으로는 덮이지 않는다
    assert ".stApp p" in selectors and "stHeadingWithActionElements" in selectors
    assert "word-break:keep-all" in body
    assert "overflow-wrap:break-word" in body  # 긴 URL·영문은 칸을 넘지 않게 끊는다


def test_screen_source_list_hides_chunk_numbers() -> None:
    html = sources_html([SourceNote(key="a", label="[사업보고서] 사업의 개요", chunk="0-0")])

    assert "사업의 개요" in html and "청크" not in html and "0-0" not in html


def _long(text: str) -> str:
    """저장할 때처럼 200자에서 자른 인용."""
    return (text + " 가나다라" * 60)[:200]


def test_excerpt_skips_table_lines_and_cuts_between_words() -> None:
    snippet = _long(
        "4,042,330 | 567,653 | 5,786,672\n- 감가상각누계액 | △2,061 | -\n※ 토지의 감가상각 설명"
    )
    shown = excerpt(snippet)

    assert shown.startswith("※ 토지의 감가상각 설명") and "|" not in shown
    words = set(snippet.split())
    assert shown.endswith("…") and all(w in words for w in shown.rstrip("…").split())
    assert not snippet.endswith(shown.rstrip("…").split()[-1])  # 잘린 끝 조각은 버린다


def test_excerpt_keeps_complete_text_as_is() -> None:
    assert excerpt("짧은 문장은\n그대로 보입니다.") == "짧은 문장은 그대로 보입니다."
    # 잘린 곳이 표 줄이면, 남은 앞 문장은 온전하다
    cut_in_table = _long("온전한 문장입니다.\n| 1 | 2 |")[:200].replace(" 가나다라", " |")
    assert excerpt(cut_in_table) == "온전한 문장입니다."


def test_excerpt_of_a_table_only_snippet_is_empty() -> None:
    assert excerpt("| 구분 | 금액 |\n| 매출 | 1,000 |") == ""
    assert excerpt("4,042,330  567,653  △2,061") == ""


@pytest.mark.parametrize(
    ("deadline", "expected"),
    [
        ("채용시 마감", "채용 시"),
        ("채용 시까지", "채용 시"),
        ("마감: 2026-12-31", "2026-12-31"),
        ("상시 채용", "상시 채용"),
        ("12월 31일까지", "12월 31일"),
    ],
)
def test_deadline_text_reads_naturally(deadline: str, expected: str) -> None:
    assert deadline_text(deadline) == expected


def _brief(deadline: str = "채용시 마감") -> JobBrief:
    return JobBrief(
        id="old-1",
        created_at=datetime(2026, 12, 11),
        posting=PostingAnalysis(
            company_name="가상식품",
            job_title="마케팅",
            responsibilities=[],
            requirements=[],
            essay_questions=[],
            deadline=deadline,
        ),
        company=CompanySnapshot(),
        news=NewsDigest(requested_days=90),
    )


def test_deadline_is_not_repeated_in_masthead_or_markdown() -> None:
    assert d_day_label("채용시 마감", datetime(2026, 12, 17).date()) == "마감: 채용 시"
    assert "- 마감: 채용 시\n" in render_markdown(_brief())


def _old_brief_json() -> str:
    """핵심 요약이 생기기 전에 저장한 파일: `key_points` 칸이 아예 없다."""
    return _brief().model_dump_json(exclude={"key_points"})


def test_view_tells_old_briefs_from_new_ones_without_a_summary() -> None:
    old = JobBrief.model_validate_json(_old_brief_json())
    new = JobBrief(**{**_brief().model_dump(), "key_points": None})
    saved = JobBrief.model_validate_json(new.model_dump_json())

    assert view_from_brief(old).summary_predates
    assert not view_from_brief(new).summary_predates
    assert not view_from_brief(saved).summary_predates


def test_removing_old_news_topics_keeps_the_old_brief_mark() -> None:
    topic = NewsTopic.model_validate(
        {
            "category": "business",
            "headline": "h",
            "summary": "s",
            "citations": [{"source_type": "news", "title": "t", "ref": "https://n.example/1"}],
        }
    )
    brief = _brief().model_copy(update={"news": NewsDigest(topics=[topic], requested_days=30)})
    old = JobBrief.model_validate_json(brief.model_dump_json(exclude={"key_points"}))

    assert view_from_brief(strip_news(old)).summary_predates


SPAN = "44~51초로 짧아 60~90초"  # 물결표 두 개면 마크다운이 사이를 취소선으로 만든다
BARE_TILDE = re.compile(r"(?<!\\)~")


def _markdown_sinks(at: AppTest) -> str:
    """마크다운으로 해석되는 글(HTML 블록은 해석되지 않아 뺀다)."""
    assert not at.exception
    values = [str(e.value) for e in [*at.markdown, *at.caption]]
    return "\n".join(v for v in values if not v.startswith("<"))


def test_answer_feedback_keeps_tildes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(state, "user_dir", lambda: tmp_path)
    result = page3_result()
    first = result.questions[0].model_copy(update={"good_answer_points": [SPAN]})
    state.save_interview(result.model_copy(update={"questions": [first]}), [])
    payload = _review_payload(
        improvements=[{"problem": SPAN, "how_to_fix": SPAN}],
        follow_ups=[SPAN],
        structure_suggestion=[SPAN],
    )
    payload["scores"]["delivery"] = {"score": 3, "reason": SPAN}
    payload["star"]["action"] = {"present": True, "comment": SPAN}
    stats = {
        "char_count": 1,
        "char_count_no_space": 1,
        "seconds_min": 44,
        "seconds_max": 51,
        "in_target_range": False,
    }
    review = AnswerReview.model_validate(
        {**payload, "question_id": "iq-01", "set_id": "s1", "stats": stats, "notes": [SPAN]}
    )
    state.save_answer_review("b1", review, first, "s1")
    at = AppTest.from_function(_interview_app, default_timeout=30)
    at.session_state["brief"] = page3_brief()
    at.session_state["iq_b1_s1"] = "iq-01"
    shown = _markdown_sinks(at.run())

    assert shown.count("44\\~51초") >= 7 and not BARE_TILDE.search(shown)


def _interview_app() -> None:
    from jobbrief.ui.tab_interview import render_interview_tab

    render_interview_tab()


def _documents_app() -> None:
    from jobbrief.ui.tab_documents import render_documents_tab

    render_documents_tab()


def test_essay_review_and_outline_keep_tildes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(state, "user_dir", lambda: tmp_path)
    brief = page2_brief()
    result = page2_result()
    outline = result.outlines[0].model_copy(update={"opening_tip": SPAN, "warnings": [SPAN]})
    state.save_documents(result.model_copy(update={"outlines": [outline]}), [QUESTION], [], brief)
    example = {"original": SPAN, "suggestion": SPAN, "reason": SPAN}
    review = EssayReview.model_validate(
        {
            **essay_review_payload(examples=[example]),
            "strengths": [SPAN],
            "missing_info": [SPAN],
            "question_id": "q1",
            "char_count": {"with_spaces": 1, "without_spaces": 1},
        }
    )
    state.save_essay_review(brief.id, review, QUESTION)
    at = AppTest.from_function(_documents_app, default_timeout=30)
    at.session_state["brief"] = brief
    shown = _markdown_sinks(at.run())

    assert shown.count("44\\~51초") >= 7 and not BARE_TILDE.search(shown)


def _tilde_view() -> BriefView:
    view = page1_view()
    risk = view.risks[0].model_copy(update={"relevance_to_job": SPAN})
    gap = view.gaps[0].model_copy(update={"reasoning": SPAN, "suggestion": SPAN})
    company = view.company.model_copy(update={"summary": SPAN, "talking_points": [SPAN]})
    return dataclasses.replace(view, risks=[risk, *view.risks[1:]], gaps=[gap], company=company)


def _folds_app() -> None:
    from jobbrief.ui.commentary import render_gap, render_risks
    from jobbrief.ui.sections import render_company
    from test_display_text import _tilde_view

    for render in (render_company, render_risks, render_gap):
        render(_tilde_view())


def test_page_one_folds_keep_tildes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(state, "user_dir", lambda: tmp_path)
    shown = _markdown_sinks(AppTest.from_function(_folds_app, default_timeout=30).run())

    assert shown.count("44\\~51초") >= 5 and not BARE_TILDE.search(shown)


def _headline_app() -> None:
    from jobbrief.schemas.brief import JobBrief
    from jobbrief.ui.headline import render_key_points
    from jobbrief.ui.runner import view_from_brief
    from test_display_text import _old_brief_json

    render_key_points(view_from_brief(JobBrief.model_validate_json(_old_brief_json())))


def test_headline_explains_why_an_old_brief_has_no_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(state, "user_dir", lambda: tmp_path)
    at = AppTest.from_function(_headline_app, default_timeout=30).run()
    shown = "\n".join(m.value for m in at.markdown)

    assert not at.exception
    assert OLD_NOTICE in shown and "데이터 없음" not in shown
