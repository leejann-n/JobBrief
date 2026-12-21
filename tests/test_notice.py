"""안내·성공·경고·오류 상자와 이모지 대신 쓰는 글자 표기."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.ui import theme
from jobbrief.ui.notice import count_html, notice_html

UI = Path(theme.__file__).parent
EMOJI = re.compile("[\U0001f000-\U0001faff\u2600-\u27bf\u23f0-\u23ff\u2b00-\u2bff]")


@pytest.mark.parametrize(
    ("kind", "label", "role"),
    [
        ("error", "오류", "alert"),
        ("warning", "주의", "alert"),
        ("info", "안내", "status"),
        ("success", "완료", "status"),
    ],
)
def test_box_has_word_label_and_screen_reader_role(kind: str, label: str, role: str) -> None:
    html = notice_html(kind, "문장")

    assert html == (
        f'<div class="jb-notebox jb-notebox-{kind}" role="{role}">'
        f"<strong>{label}</strong><span>문장</span></div>"
    )


def test_box_escapes_html_and_keeps_bold_and_code() -> None:
    html = notice_html("info", "**데이터 없음** — <b>x</b>\n\n`.env` 확인")

    assert "<strong>데이터 없음</strong> — &lt;b&gt;x&lt;/b&gt; <code>.env</code> 확인" in html
    assert "\n" not in html  # 빈 줄이 있으면 마크다운으로 다시 해석된다


def test_boxes_differ_by_border_not_only_color() -> None:
    css = theme.CSS
    assert f"border:1px solid {theme.INK}" in css.split(".jb-notebox{")[1].split("}")[0]
    error = css.split(".jb-notebox-error{")[1].split("}")[0]
    warning = css.split(".jb-notebox-warning{")[1].split("}")[0]
    assert f"border:3px solid {theme.ACCENT}" in error
    assert f"border:3px solid {theme.INK}" in warning


@pytest.mark.parametrize(
    ("over", "label", "spoken"),
    [
        (True, "주의", "글자 수 제한을 넘었습니다."),
        (False, "", "글자 수 제한 안입니다."),
    ],
)
def test_count_line_announces_only_the_over_state(over: bool, label: str, spoken: str) -> None:
    html = count_html("공백 포함 742자 / 700자", over=over, limited=True)

    assert 'role="alert"' not in html
    # 읽어 주는 영역에는 숫자 없이 초과 여부만 둔다. 문장이 바뀔 때만 다시 읽는다
    assert f'<span class="jb-sr" role="status">{spoken}</span>' in html
    assert f"<strong>{label}</strong><span>공백 포함 742자 / 700자</span>" in html
    assert ("jb-notebox-warning" in html) is over


def test_count_line_without_limit_says_nothing() -> None:
    assert '<span class="jb-sr" role="status"></span>' in count_html(
        "공백 포함 3자", over=False, limited=False
    )


def test_inline_code_is_about_ninety_percent() -> None:
    assert '[data-testid="stMarkdownContainer"] code{font-size:.9em}' in theme.CSS


def test_ui_uses_only_the_shared_box_and_no_emoji() -> None:
    banned = re.compile(r"st\.(success|info|warning|error)\b")
    for path in sorted(UI.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        assert not banned.search(source), path.name
        assert not EMOJI.search(source), path.name


def _progress_app() -> None:
    import streamlit as st

    from jobbrief.ui.components import render_progress
    from jobbrief.ui.runner import BriefRun

    run = BriefRun(graph=None, sink=None)  # type: ignore[arg-type]
    run.statuses = {"parse_posting": "done", "resolve_company": "start", "news_digest": "error"}
    render_progress(run, st.container())


def test_progress_states_are_words() -> None:
    at = AppTest.from_function(_progress_app, default_timeout=30).run()

    assert not at.exception
    lines = [m.value for m in at.markdown]
    assert lines[0].startswith("완료 · ") and lines[1].startswith("진행 중 · ")
    # 실패 줄은 굵은 적갈색 글씨로 구분한다
    assert lines[2].startswith('<span class="jb-fail">실패 · ')
    assert f".jb-fail{{color:{theme.ACCENT};font-weight:700}}" in theme.CSS


def _interview_app() -> None:
    from jobbrief.graph.footnotes import Footnotes
    from jobbrief.schemas.documents import RubricScore
    from jobbrief.schemas.interview import (
        AnswerReview,
        AnswerScores,
        AnswerStats,
        InterviewQuestion,
        StarCheck,
        StarItem,
    )
    from jobbrief.ui.interview_column import render_opinion, render_question

    score = RubricScore(score=3, reason="근거")
    yes, no = StarItem(present=True, comment="좋음"), StarItem(present=False, comment="부족함")
    question = InterviewQuestion(id="iq-01", category="job", question="질문?")
    render_question(1, question, {}, Footnotes(), from_posting=True, practicing=True)
    render_opinion(
        AnswerReview(
            question_id="iq-01",
            star=StarCheck(situation=yes, task=no, action=yes, result=no),
            scores=AnswerScores(
                answers_question=score, specificity=score, company_link=score, delivery=score
            ),
            stats=AnswerStats(
                char_count=10,
                char_count_no_space=8,
                seconds_min=2,
                seconds_max=2,
                in_target_range=False,
            ),
        )
    )


def test_interview_marks_are_words() -> None:
    at = AppTest.from_function(_interview_app, default_timeout=30).run()

    assert not at.exception
    md = "\n".join(m.value for m in at.markdown)
    assert "연습 중" in md
    assert "- 상황 · 있음: 좋음" in md and "- 과제 · 없음: 부족함" in md
