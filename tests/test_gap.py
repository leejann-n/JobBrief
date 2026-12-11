"""갭 분석 테스트(FakeLLM)."""

from __future__ import annotations

import json
import logging

import pytest

from jobbrief.analysis.gap import GapIncompleteError, analyze_gap, build_company_context
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.brief import RiskAnalysis, RiskItem
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.company import CompanySnapshot
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.posting import PostingAnalysis, Requirement


def _req(name: str, required: bool = True) -> Requirement:
    return Requirement(name=name, category="hard_skill", required=required, evidence_text=name)


POSTING = PostingAnalysis(
    company_name="삼성전자",
    job_title="분석",
    responsibilities=[],
    requirements=[_req("Python"), _req("SQL"), _req("Tableau", required=False)],
    essay_questions=[],
    keywords=["반도체", "수율"],
)
EXPS = [
    Experience(
        id="exp-01", title="불량 예측", actions=["모델 구현"], results=["87%"], skills=["Python"]
    ),
    Experience(id="exp-02", title="인턴", actions=["집계"], results=[], skills=["SQL"]),
]


def _gap(
    req: str, strength: str = "strong", ids: list[str] | None = None, sug: str | None = None
) -> dict:
    return {
        "requirement": req,
        "strength": strength,
        "evidence_experience_ids": ["exp-01"] if ids is None else ids,
        "reasoning": "이유",
        "suggestion": sug,
    }


def _resp(gaps: list[dict], summary: str = "요약") -> str:
    return json.dumps({"gaps": gaps, "fit_summary": summary}, ensure_ascii=False)


def test_complete_result_in_posting_order_single_call() -> None:
    llm = FakeLLMClient(
        [_resp([_gap("Tableau", "none", [], "작은 대시보드 만들기"), _gap("sql"), _gap("파이썬")])]
    )
    result = analyze_gap(POSTING, EXPS, llm=llm)
    assert [g.requirement for g in result.gaps] == ["Python", "SQL", "Tableau"]
    assert result.fit_summary == "요약" and len(llm.calls) == 1


def test_invalid_experience_ids_removed_and_downgraded(caplog: pytest.LogCaptureFixture) -> None:
    llm = FakeLLMClient(
        [
            _resp(
                [
                    _gap("Python", "strong", ["exp-01", "exp-99"]),
                    _gap("SQL", "partial", ["exp-77"], "연습"),
                    _gap("Tableau", "none", ["exp-01"], "연습"),
                ]
            )
        ]
    )
    with caplog.at_level(logging.WARNING):
        result = analyze_gap(POSTING, EXPS, llm=llm)
    by = {g.requirement: g for g in result.gaps}
    assert by["Python"].evidence_experience_ids == ["exp-01"]
    assert by["SQL"].strength == "none" and by["SQL"].evidence_experience_ids == []
    assert by["Tableau"].evidence_experience_ids == []  # none은 근거 없음
    assert all(set(g.evidence_experience_ids) <= {"exp-01", "exp-02"} for g in result.gaps)


def test_strong_drops_suggestion() -> None:
    llm = FakeLLMClient(
        [_resp([_gap("Python", sug="필요 없음"), _gap("SQL"), _gap("Tableau", "none", [])])]
    )
    assert analyze_gap(POSTING, EXPS, llm=llm).gaps[0].suggestion is None


def test_missing_requirements_are_requested_once() -> None:
    llm = FakeLLMClient(
        [
            _resp([_gap("Python")], "전체 요약"),
            _resp([_gap("SQL"), _gap("Tableau", "none", [])], ""),
        ]
    )
    result = analyze_gap(POSTING, EXPS, llm=llm)
    assert [g.requirement for g in result.gaps] == ["Python", "SQL", "Tableau"]
    assert result.fit_summary == "전체 요약"
    assert len(llm.calls) == 2
    retry_user = llm.calls[1][1]
    assert "빠졌습니다" in retry_user
    assert '"name": "SQL"' in retry_user and '"name": "Python"' not in retry_user


def test_required_still_missing_after_retry_raises() -> None:
    llm = FakeLLMClient([_resp([_gap("Python")]), _resp([_gap("Tableau", "none", [])], "")])
    with pytest.raises(GapIncompleteError, match="SQL"):
        analyze_gap(POSTING, EXPS, llm=llm)


def test_optional_missing_after_retry_only_warns() -> None:
    llm = FakeLLMClient([_resp([_gap("Python"), _gap("SQL")]), _resp([], "")])
    result = analyze_gap(POSTING, EXPS, llm=llm)
    assert [g.requirement for g in result.gaps] == ["Python", "SQL"]


def test_unknown_requirement_and_duplicates_ignored() -> None:
    llm = FakeLLMClient(
        [
            _resp(
                [
                    _gap("Python"),
                    _gap("파이썬", "none", []),
                    _gap("Rust"),
                    _gap("SQL"),
                    _gap("Tableau"),
                ]
            )
        ]
    )
    result = analyze_gap(POSTING, EXPS, llm=llm)
    assert [g.requirement for g in result.gaps] == ["Python", "SQL", "Tableau"]
    assert result.gaps[0].strength == "strong"  # 먼저 나온 항목 유지


def test_empty_experience_db_skips_llm() -> None:
    llm = FakeLLMClient([])
    result = analyze_gap(POSTING, [], llm=llm)
    assert {g.strength for g in result.gaps} == {"none"} and len(result.gaps) == 3
    assert llm.calls == []


def test_build_company_context() -> None:
    assert "(회사 정보 없음)" not in build_company_context(POSTING)  # 키워드는 항상 있음
    empty = PostingAnalysis(
        company_name="x", job_title="y", responsibilities=[], requirements=[], essay_questions=[]
    )
    assert build_company_context(empty) == "(회사 정보 없음)"
    cite = Citation(source_type="business_report", title="t", ref="r")
    risks = RiskAnalysis(
        risks=[RiskItem(title="환율", description="d", citations=[cite])],
        business_direction=[RiskItem(title="AI 투자", description="d", citations=[cite])],
    )
    snap = CompanySnapshot(corp_code="1", summary="요약문", available=True)
    ctx = build_company_context(POSTING, snap, risks)
    assert "요약문" in ctx and "AI 투자" in ctx and "환율" in ctx and "수율" in ctx
