"""제호(신문 머리) 표시 로직 테스트. 순수 함수만 다룬다."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from jobbrief.schemas.brief import JobBrief, RiskItem
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.company import CompanySnapshot
from jobbrief.schemas.news import NewsDigest
from jobbrief.schemas.posting import PostingAnalysis
from jobbrief.ui.masthead import coverage_lines, d_day_label, dateline, masthead_html

TODAY = date(2026, 12, 17)


def _cite(day: str, source: str = "business_report") -> Citation:
    return Citation(source_type=source, title="II. 사업의 내용", ref="r:1:0", date=day)


def _brief(*, deadline: str | None = "2026-12-31", cited: list[str] | None = None) -> JobBrief:
    risks = [
        RiskItem(title=f"리스크 {i}", description="설명", citations=[_cite(d)])
        for i, d in enumerate(cited or [])
    ]
    return JobBrief(
        id="b-1",
        created_at=datetime(2026, 12, 17, 9, 55),
        posting=PostingAnalysis(
            company_name="가상전자<script>",
            job_title="공정 데이터 분석",
            responsibilities=[],
            requirements=[],
            essay_questions=[],
            deadline=deadline,
        ),
        company=CompanySnapshot(),
        news=NewsDigest(requested_days=90),
        risks=risks,
    )


@pytest.mark.parametrize(
    ("deadline", "expected"),
    [
        ("2026-12-31", "마감 D-14"),
        ("2026-12-17", "마감 D-DAY"),
        ("2026-12-16", "마감 지남"),
        ("채용시 마감", "마감: 채용 시"),
        (None, None),
        ("", None),
    ],
)
def test_d_day_label(deadline: str | None, expected: str | None) -> None:
    assert d_day_label(deadline, TODAY) == expected


def test_dateline_is_korean_date_with_weekday() -> None:
    assert dateline(TODAY) == "2026년 12월 17일 목요일"


def test_coverage_uses_latest_report_filing_date_and_disclosure_window() -> None:
    lines = coverage_lines(_brief(cited=["2025-03-11", "20260310"]))

    assert lines == ["사업보고서 2026.03.10 공시", "공시 목록 최근 90일"]


def test_coverage_omits_report_line_when_nothing_is_cited() -> None:
    assert coverage_lines(_brief()) == ["공시 목록 최근 90일"]
    assert coverage_lines(None) == ["브리프를 만들면 표시됩니다"]


def test_masthead_shows_title_tagline_and_escaped_posting() -> None:
    html = masthead_html(_brief(), today=TODAY, demo=False)

    assert "THE JOBBRIEF" in html
    assert "분석 지면에는 출처가 붙습니다" in html and "모든 기사" not in html
    assert "2026년 12월 17일 목요일" in html
    assert "가상전자&lt;script&gt; · 공정 데이터 분석 · 마감 D-14" in html
    assert "<script>" not in html
    assert "가상 공고" not in html
    assert "\n" not in html  # 마크다운이 들여쓴 줄을 코드 블록으로 읽지 않게 한 줄


def test_masthead_demo_label_only_when_enabled() -> None:
    assert "가상 공고 · 예시 화면" in masthead_html(None, today=TODAY, demo=True)
    assert "가상 공고" not in masthead_html(None, today=TODAY, demo=False)


def test_masthead_without_brief_has_no_posting_line() -> None:
    html = masthead_html(None, today=TODAY, demo=False)

    assert "오늘의 지면" in html and "취재 기준" in html
    assert "마감" not in html
