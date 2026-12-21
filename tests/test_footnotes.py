"""각주: 핵심 요약의 근거 ID를 출처로 바꾸고 번호를 매긴다(외부 호출 없음)."""

from __future__ import annotations

from datetime import date

from jobbrief.graph.footnotes import Footnotes, basis_sources
from jobbrief.schemas.brief import GapItem, RiskItem
from jobbrief.schemas.citation import Citation, SourceNote
from jobbrief.schemas.company import CompanySnapshot, FinancialYear
from jobbrief.schemas.news import DisclosureItem, NewsDigest
from jobbrief.ui.runner import BriefView

OVERVIEW = Citation(
    source_type="business_report",
    title="II. 사업의 내용 > 1. 사업의 개요",
    ref="20260310000001:3:0",
    date="2026-03-10",
)


def _view(**overrides) -> BriefView:
    base = {
        "company": CompanySnapshot(
            available=True,
            fs_basis="CFS",
            overview_citations=[OVERVIEW],
            financials=[FinancialYear(year=y, fs_div="CFS") for y in (2025, 2024, 2023)],
        ),
        "news": NewsDigest(
            disclosures=[
                DisclosureItem(
                    rcept_no="20261201000001",
                    report_nm="유상증자결정",
                    rcept_date=date(2026, 12, 1),
                )
            ],
            requested_days=90,
        ),
        "risks": [RiskItem(title="환율", description="설명", citations=[OVERVIEW])],
        "gaps": [
            GapItem(
                requirement="Python",
                strength="strong",
                evidence_experience_ids=["exp-01", "exp-03"],
                reasoning="r",
            ),
            GapItem(requirement="Tableau", strength="none", reasoning="r"),
        ],
    }
    return BriefView(**{**base, **overrides})


def test_company_cites_report_sections_and_financial_statements() -> None:
    notes = basis_sources(_view(), "company")

    assert [n.label for n in notes] == [
        "[사업보고서] II. 사업의 내용 > 1. 사업의 개요 (2026-03-10)",
        "DART 사업보고서 연결재무제표 (2023~2025년)",
    ]
    assert notes[0].url and "20260310000001" in notes[0].url and notes[0].chunk == "3-0"
    assert notes[1].url is None


def test_disclosure_risk_and_gap_sources() -> None:
    view = _view()

    [disc] = basis_sources(view, "disc:1")
    assert disc.label == "[공시] 유상증자결정 (2026-12-01)"
    assert disc.url and disc.url.endswith("rcpNo=20261201000001")
    assert basis_sources(view, "risk:1")[0].chunk == "3-0"
    assert (
        basis_sources(view, "gap:Python")[0].label == "내 경험 DB exp-01, exp-03 · 「Python」 비교"
    )
    assert (
        basis_sources(view, "gap:Tableau")[0].label == "내 경험 DB에 근거 없음 · 「Tableau」 비교"
    )


def test_unknown_basis_gives_no_source() -> None:
    view = _view()

    for basis in ("disc:0", "disc:9", "risk:2", "dir:1", "gap:없는역량", "news:1", "엉뚱"):
        assert basis_sources(view, basis) == []


def test_same_source_keeps_one_number() -> None:
    notes = Footnotes()
    a, b = SourceNote(key="a", label="A"), SourceNote(key="b", label="B")

    assert notes.add([a, b]) == [1, 2]
    assert notes.add([b, b]) == [2]
    assert [n.label for n in notes.items] == ["A", "B"]
