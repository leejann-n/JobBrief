"""1면 3단(경제면·해설·칼럼)과 공시 단신 화면(외부 호출 없음)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.schemas.brief import GapItem, RiskItem
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.company import CompanySnapshot, FinancialYear
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.news import DisclosureItem, NewsDigest
from jobbrief.schemas.posting import PostingAnalysis, Requirement
from jobbrief.ui import state, theme
from jobbrief.ui.page_notes import page_notes
from jobbrief.ui.runner import SECTION_NODES, BriefView
from jobbrief.ui.sections import financial_table_html

WON = 10**12


def _cite(chunk: int) -> Citation:
    return Citation(
        source_type="business_report", title=f"절{chunk}", ref=f"20260310000001:{chunk}:0"
    )


def _risk(title: str, chunk: int) -> RiskItem:
    return RiskItem(
        title=title,
        description=f"{title} 설명",
        relevance_to_job=f"{title} 직무 연결",
        citations=[_cite(chunk)],
    )


def _years(*rows: tuple[int, int, int, int], unit: int = WON) -> list[FinancialYear]:
    return [
        FinancialYear(
            year=y,
            fs_div="CFS",
            revenue=r * unit,
            operating_income=o * unit,
            net_income=n * unit,
            operating_margin=12.5,
            debt_ratio=30.0,
        )
        for y, r, o, n in rows
    ]


def page1_view() -> BriefView:
    """세 단이 모두 채워진 뷰."""
    requirement = {"category": "hard_skill", "required": True, "evidence_text": "x"}
    names = ("Python", "협업", "대시보드")
    return BriefView(
        posting=PostingAnalysis(
            company_name="가상전자",
            job_title="공정 분석",
            responsibilities=[],
            requirements=[Requirement(name=n, **requirement) for n in names],
            essay_questions=[],
        ),
        corp_code="00000001",
        company=CompanySnapshot(
            corp_code="00000001",
            profile={"대표자": "홍길순", "주소": "경기 가상시", "설립일": "19870101"},
            financials=_years((2025, 24, 3, 2), (2024, 21, 2, 1), (2023, 18, 1, 1)),
            fs_basis="CFS",
            summary="실적 해석 문장",
            talking_points=["활용 포인트 문장"],
            available=True,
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
        risks=[_risk("가격 위험", 1), _risk("환율 위험", 2), _risk("셋째 위험", 3)],
        business_direction=[_risk("수율 확보", 4)],
        risk_available=True,
        report_year=2025,
        experiences_loaded=True,
        gaps=[
            GapItem(
                requirement="Python",
                strength="strong",
                evidence_experience_ids=["exp-01"],
                reasoning="판단 문장",
            ),
            GapItem(
                requirement="협업",
                strength="partial",
                evidence_experience_ids=["exp-02"],
                reasoning="r",
            ),
            GapItem(requirement="대시보드", strength="none", reasoning="r", suggestion="보완 문장"),
        ],
        fit_summary="적합도 문장",
        done=set(SECTION_NODES.values()),
    )


def _page1_app() -> None:
    from jobbrief.ui.commentary import render_gap, render_risks
    from jobbrief.ui.sections import render_company, render_news
    from test_ui_page1 import page1_view

    for render in (render_company, render_risks, render_gap, render_news):
        render(page1_view())


@pytest.fixture
def page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppTest:
    monkeypatch.setattr(state, "user_dir", lambda: tmp_path)
    titles = (("exp-01", "불량 예측"), ("exp-02", "물류 인턴"))
    state.experience_store().save([Experience(id=i, title=t) for i, t in titles])
    at = AppTest.from_function(_page1_app, default_timeout=30).run()
    assert not at.exception
    return at


def _texts(elements) -> str:
    return "\n".join(str(getattr(e, "value", "")) for e in elements)


def _outside_folds(at: AppTest) -> str:
    folded = {m.value for e in at.expander for m in e.markdown}
    return "\n".join(m.value for m in at.markdown if m.value not in folded)


def _fold(at: AppTest, label: str) -> str:
    [fold] = [e for e in at.expander if e.label.startswith(label)]
    assert fold.proto.expanded is False
    return _texts(fold.markdown)


def test_economy_column_shows_table_with_growth_and_no_chart(page: AppTest) -> None:
    body = _outside_folds(page)

    assert "경제면" in body and "회사 한눈에 보기" in body
    assert "대표 홍길순 · 경기 가상시 · 1987년 설립" in body
    for cell in ("단위 조원", "24.00", "+14.3%", "+50.0%", "+100.0%"):
        assert cell in body
    assert "연결재무제표" in body
    assert not page.get("arrow_vega_lite_chart") and not page.dataframe
    fold = _fold(page, "회사 설명 더 보기")
    for text in ("실적 해석 문장", "활용 포인트 문장"):
        assert text in fold


def test_ratios_are_table_rows_not_sentences(page: AppTest) -> None:
    body = _outside_folds(page)

    for label, value in (("영업이익률", "12.5%"), ("부채비율", "30.0%")):
        row = body.split(f'<th scope="row">{label}</th>')[1].split("</tr>")[0]
        assert row.count(f"<td>{value}</td>") == 3
        assert row.endswith('<td class="jb-yoy">–</td>')  # 비율의 증감은 계산하지 않는다
    fold = _fold(page, "회사 설명 더 보기")
    assert "영업이익률" not in fold and "부채비율" not in fold


def test_fold_does_not_repeat_the_profile_line(page: AppTest) -> None:
    fold = _fold(page, "회사 설명 더 보기")

    for repeated in ("대표자", "주소", "설립일", "19870101"):
        assert repeated not in fold


def test_explanatory_notes_are_smaller_than_the_table() -> None:
    # Streamlit 본문 글자 크기가 클래스 하나짜리 규칙을 이기므로 선택자를 더 좁힌다
    assert '[data-testid="stMarkdownContainer"] .jb-footnote{font-size:12px}' in theme.CSS
    assert "font-size:13px" in theme.CSS.split(".jb-fin{")[1].split("}")[0]


def test_table_uses_eok_unit_and_says_when_growth_cannot_be_computed() -> None:
    eok = 10**8
    html = financial_table_html(_years((2025, 900, 50, 40), (2024, 800, -10, 0), unit=eok))

    assert "단위 억원" in html and "900" in html and "+12.5%" in html
    assert html.count("산출 불가") == 2  # 전년이 0 이하(영업이익, 순이익)


def test_commentary_column_shows_two_per_kind_and_folds_the_rest(page: AppTest) -> None:
    body = _outside_folds(page)

    assert "가격 위험 설명" in body and "환율 위험 설명" in body and "수율 확보 설명" in body
    assert "셋째 위험" not in body
    shown = _fold(page, "직무 연결·인용 원문")
    for text in ("가격 위험 직무 연결", "수율 확보 직무 연결", "절1"):
        assert text in shown
    assert "셋째 위험" not in shown  # 보이는 항목만
    rest = _fold(page, "나머지 1건")
    for text in ("셋째 위험 설명", "셋째 위험 직무 연결", "절3"):
        assert text in rest
    assert "가격 위험" not in rest


def test_column_shows_match_counts_and_folds_reasons(page: AppTest) -> None:
    body = _outside_folds(page)

    assert "요구 역량 3개 중 <strong>1개 충족</strong> · 1개 일부 · 1개 부족" in body
    assert '<p class="jb-profile">요구 역량' in body  # 요약 줄은 설명 문구 크기가 아니다
    assert "내 경험 DB의 불량 예측, 물류 인턴" in body
    fold = _fold(page, "판단 근거와 보완 방법")
    for text in ("판단 문장", "보완 문장", "필수"):
        assert text in fold


def test_fit_summary_is_a_bordered_box_not_a_success_banner(page: AppTest) -> None:
    body = _outside_folds(page)

    assert '<div class="jb-fit"><b>적합도 요약</b><p>적합도 문장</p></div>' in body
    assert "jb-notebox-success" not in body


def test_disclosure_briefs_keep_title_date_and_link(page: AppTest) -> None:
    body = _outside_folds(page)

    assert "공시 단신 · 요즘 이 회사는" in body and "최신순" in body and "최근 90일" in body
    assert "유상증자결정" in body and "12.09" in body and "rcpNo=20261209000001" in body


def test_page_footnotes_number_headline_then_columns_once() -> None:
    notes = page_notes(page1_view())

    assert notes.risks == [[1], [2]] and notes.directions == [[3]]
    assert notes.gap == [4]
    assert [n.label for n in notes.notes.items][-1] == "내 경험 DB exp-01, exp-02"
