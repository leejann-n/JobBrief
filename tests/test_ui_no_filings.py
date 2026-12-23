"""DART 자료가 없는 회사의 안내 문구, 질의 영역 숨김, 사이드바 연결 표시."""

# ruff: noqa: F811  (가져온 픽스처를 인자로 다시 받는다)

from __future__ import annotations

from datetime import date

import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.config import get_settings
from jobbrief.schemas.news import DisclosureItem
from jobbrief.ui.components import company_skip_reason, has_financial_data
from jobbrief.ui.runner import view_from_brief
from jobbrief.ui.sidebar import connection_line_html, missing_key_message
from jobbrief.ui.state import api_status
from test_demo_mode import APP, _texts
from test_interview import _brief


def _no_financials(*, disclosures: list[DisclosureItem], errors: dict[str, str] | None = None):
    brief = _brief()
    return brief.model_copy(
        update={
            "company": brief.company.model_copy(update={"available": False}),
            "news": brief.news.model_copy(update={"disclosures": disclosures}),
            "data_availability": {"dart": True, "report": False},
            "errors": errors or {},
        }
    )


def test_company_without_filings_is_told_apart_from_a_matching_failure() -> None:
    no_filings = company_skip_reason(view_from_brief(_no_financials(disclosures=[])))
    assert no_filings == "DART 공시가 없는 회사라 재무·리스크 분석을 건너뜁니다."

    unmatched = _brief().model_copy(
        update={"data_availability": {"dart": False}, "company_resolution": "not_found"}
    )
    reason = company_skip_reason(view_from_brief(unmatched)) or ""
    assert "찾지 못했습니다" in reason and "건너뜁니다" in reason and reason != no_filings


def test_company_with_filings_but_no_annual_report_is_not_called_unfiled() -> None:
    item = DisclosureItem(
        rcept_no="20261201000001", report_nm="감사보고서", rcept_date=date(2026, 4, 1)
    )
    reason = company_skip_reason(view_from_brief(_no_financials(disclosures=[item]))) or ""
    assert "사업보고서 재무제표가 없는" in reason and "공시가 없는" not in reason


@pytest.mark.parametrize("key", ["prepare_company_data.financials", "company_snapshot"])
def test_a_failed_fetch_is_not_reported_as_no_filings(key: str) -> None:
    view = view_from_brief(_no_financials(disclosures=[], errors={key: "DartError: timeout"}))
    assert company_skip_reason(view) is None


def test_finance_query_is_hidden_only_when_data_is_known_to_be_missing() -> None:
    brief = _brief()
    assert has_financial_data(brief)  # 옛 브리프(표시 없음)는 숨기지 않는다
    assert not has_financial_data(brief.model_copy(update={"data_availability": {"dart": False}}))
    assert not has_financial_data(_no_financials(disclosures=[]))


def test_connection_line_has_a_named_dot_per_key_and_warns_only_when_missing() -> None:
    status = {"Anthropic": True, "DART": False}
    html = connection_line_html(status)
    assert html.count("●") == 2
    assert 'title="Anthropic 설정됨"' in html and 'title="DART 없음"' in html
    assert "DART" in (missing_key_message(status) or "")
    assert missing_key_message({"Anthropic": True, "DART": True}) is None


def test_empty_key_values_count_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("DART_API_KEY", "")
    get_settings.cache_clear()
    try:
        status = api_status()
        assert status["Anthropic"] is False and status["DART"] is False
    finally:
        get_settings.cache_clear()


def test_app_shows_the_reason_in_headline_and_economy_and_hides_the_query(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DEMO_MODE", "false")
    get_settings.cache_clear()
    try:
        at = AppTest.from_file(APP, default_timeout=30)
        at.session_state["brief"] = _no_financials(disclosures=[])
        at.run()
        md = _texts(at.tabs[0].markdown)
        assert "DART 공시가 없는 회사라" in md
        assert "숫자로 물어보기" not in md
        assert not [t for t in at.tabs[0].text_input if t.key == "jb_fq_question"]
    finally:
        get_settings.cache_clear()
