"""핵심 요약 테스트: 근거 ID 검증, 데이터 없음 처리."""

from __future__ import annotations

import json
import logging
from datetime import date

import pytest

from jobbrief.analysis.key_summary import BriefEvidence, build_evidence, build_key_points
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.brief import GapItem, RiskItem
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.company import CompanySnapshot
from jobbrief.schemas.news import DisclosureItem, NewsDigest
from jobbrief.schemas.posting import PostingAnalysis

POSTING = PostingAnalysis(
    company_name="가상전자",
    job_title="공정 분석",
    responsibilities=[],
    requirements=[],
    essay_questions=[],
)
CITE = Citation(source_type="business_report", title="t", ref="2026:1:0")
COMPANY = CompanySnapshot(
    corp_code="1", available=True, business_overview="반도체를 만듭니다.", summary="성장했습니다."
)
NEWS = NewsDigest(
    requested_days=30,
    disclosures=[
        DisclosureItem(
            rcept_no="20261201000001", report_nm="유상증자결정", rcept_date=date(2026, 12, 1)
        )
    ],
)
RISKS = [RiskItem(title="가격 경쟁", description="경쟁이 심합니다", citations=[CITE])]
GAPS = [
    GapItem(
        requirement="Python",
        strength="strong",
        reasoning="프로젝트",
        evidence_experience_ids=["e1"],
    )
]


def _evidence() -> BriefEvidence:
    return build_evidence(POSTING, COMPANY, NEWS, RISKS, [], GAPS, "적합")


def _llm(payload: dict) -> FakeLLMClient:
    return FakeLLMClient([json.dumps(payload, ensure_ascii=False)])


def test_evidence_ids_cover_all_sections() -> None:
    ev = _evidence()
    assert ev.ids == {"company", "disc:1", "risk:1", "gap:Python"}
    assert ev.disclosures == "[disc:1] 2026-12-01 유상증자결정"  # 제목만 넣는다


def test_evidence_uses_the_same_gap_labels_as_the_screen() -> None:
    gaps = [
        GapItem(requirement=name, strength=strength, reasoning="r")
        for name, strength in (("a", "strong"), ("b", "partial"), ("c", "none"))
    ]
    text = build_evidence(POSTING, COMPANY, NEWS, RISKS, [], gaps, "적합").gaps
    assert "[gap:a] (충족)" in text and "[gap:b] (일부)" in text and "[gap:c] (부족)" in text


def test_valid_ids_kept_invalid_removed(caplog: pytest.LogCaptureFixture) -> None:
    llm = _llm(
        {
            "company": {"text": "성장 중", "basis": ["company", "disc:9"]},
            "fit": {"text": "Python 강점", "basis": ["gap:없는역량"]},
            "recent_issue": {"text": "가격 경쟁", "basis": ["company", "risk:1", "disc:1"]},
        }
    )
    with caplog.at_level(logging.WARNING):
        kp = build_key_points(POSTING, _evidence(), llm=llm)
    assert kp is not None
    assert kp.company.basis == ["company"]
    assert kp.fit is None  # 유효한 근거가 하나도 없으면 버린다
    assert kp.recent_issue.basis == ["risk:1", "disc:1"]  # 최근 이슈는 리스크·사업 방향·공시만


def test_disclosure_alone_is_not_enough_when_report_evidence_exists() -> None:
    llm = _llm({"recent_issue": {"text": "증자", "basis": ["disc:1"]}})

    assert build_key_points(POSTING, _evidence(), llm=llm).recent_issue is None


def test_disclosure_alone_is_used_when_there_is_no_report_evidence() -> None:
    llm = _llm({"recent_issue": {"text": "증자", "basis": ["disc:1"]}})
    evidence = build_evidence(POSTING, COMPANY, NEWS, [], [], GAPS, "적합")

    assert build_key_points(POSTING, evidence, llm=llm).recent_issue.basis == ["disc:1"]


def test_amounts_in_text_are_humanized() -> None:
    llm = _llm({"company": {"text": "영향 435,059백만원", "basis": ["company"]}})
    kp = build_key_points(POSTING, _evidence(), llm=llm)
    assert kp.company.text == "영향 약 4,351억 원"
    assert kp.fit is None and kp.recent_issue is None  # null/누락은 None


def test_empty_evidence_skips_llm() -> None:
    llm = FakeLLMClient([])
    empty = build_evidence(POSTING, None, None, [], [], [], "")
    assert empty.empty
    assert build_key_points(POSTING, empty, llm=llm) is None
    assert llm.calls == []
