"""리스크·사업 방향 분석 테스트(가짜 검색기 + FakeLLM)."""

from __future__ import annotations

import json

from jobbrief.analysis.risk import analyze_risks
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.posting import PostingAnalysis
from jobbrief.schemas.report import RetrievedChunk


def _chunk(cid: str, score: float = 0.8, year: int = 2025, text: str = "본문") -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=cid,
        text=text,
        corp_code="00126380",
        corp_name="삼성전자",
        rcept_no="20260310002820",
        rcept_dt="20260310",
        bsns_year=year,
        section_path="II. 사업의 내용 > 7. 기타 참고사항",
        score=score,
    )


class FakeRetriever:
    def __init__(self, risks: list[RetrievedChunk], direction: list[RetrievedChunk]) -> None:
        self._risks, self._direction = risks, direction

    def retrieve_risks(self, corp_code: str) -> list[RetrievedChunk]:
        return self._risks

    def retrieve_direction(self, corp_code: str) -> list[RetrievedChunk]:
        return self._direction


POSTING = PostingAnalysis(
    company_name="삼성전자",
    job_title="공정 데이터 분석",
    responsibilities=["수율 개선"],
    requirements=[],
    essay_questions=[],
)


def _llm(risks: list[dict], direction: list[dict]) -> FakeLLMClient:
    return FakeLLMClient([json.dumps({"risks": risks, "business_direction": direction})])


def _item(title: str, ids: list[str], rel: str | None = "직무 연결") -> dict:
    return {"title": title, "description": "설명", "relevance_to_job": rel, "chunk_ids": ids}


def test_ids_become_citations_and_unsupported_items_dropped() -> None:
    retriever = FakeRetriever([_chunk("r:1:0"), _chunk("r:1:1")], [_chunk("r:2:0")])
    llm = _llm(
        [
            _item("환율 위험", ["r:1:0", "bogus"]),
            _item("근거 없는 일반론", ["bogus"]),
            _item("빈 인용", []),
        ],
        [_item("신사업", ["r:2:0"])],
    )
    result = analyze_risks("00126380", "삼성전자", POSTING, llm=llm, retriever=retriever)
    assert result.available and result.report_year == 2025
    assert [r.title for r in result.risks] == ["환율 위험"]
    assert [c.ref for c in result.risks[0].citations] == ["r:1:0"]
    assert result.risks[0].relevance_to_job == "직무 연결"
    assert result.business_direction[0].citations[0].source_type == "business_report"
    assert all(r.citations for r in [*result.risks, *result.business_direction])


def test_no_posting_clears_relevance_and_uses_unspecified() -> None:
    retriever = FakeRetriever([_chunk("r:1:0")], [])
    llm = _llm([_item("환율 위험", ["r:1:0"], rel="멋대로 쓴 연결")], [])
    result = analyze_risks("00126380", "삼성전자", None, llm=llm, retriever=retriever)
    assert result.risks[0].relevance_to_job is None
    assert "(미지정)" in llm.calls[0][1]


def test_no_report_returns_unavailable_without_llm_call() -> None:
    llm = FakeLLMClient([])
    result = analyze_risks("1", "무명", POSTING, llm=llm, retriever=FakeRetriever([], []))
    assert result.available is False and result.risks == [] and llm.calls == []


def test_chunk_limits_and_direction_dedup() -> None:
    risks = [_chunk(f"r:{i}:0", score=i / 100) for i in range(30)]
    direction = [_chunk("r:29:0", score=0.99)] + [
        _chunk(f"d:{i}:0", score=i / 100) for i in range(15)
    ]
    llm = _llm([], [])
    analyze_risks("1", "회사", POSTING, llm=llm, retriever=FakeRetriever(risks, direction))
    user = llm.calls[0][1]
    assert user.count("[r:") == 20 + 0 and user.count("[d:") == 10
    assert "[r:29:0]" in user and "[r:0:0]" not in user  # 점수 상위만, 방향 쪽 중복 제외


def test_report_year_is_most_common() -> None:
    retriever = FakeRetriever(
        [_chunk("a", year=2024), _chunk("b", year=2025), _chunk("c", year=2025)], []
    )
    result = analyze_risks("1", "회사", POSTING, llm=_llm([], []), retriever=retriever)
    assert result.report_year == 2025


def test_business_risks_come_before_financial_and_amounts_are_humanized() -> None:
    retriever = FakeRetriever([_chunk("r:1:0"), _chunk("r:1:1"), _chunk("r:1:2")], [])
    fx = {**_item("환율 변동", ["r:1:0"]), "category": "financial"}
    fx["description"] = "환율 5% 변동 시 435,059백만원 영향"
    price = {**_item("가격 경쟁", ["r:1:1"]), "category": "business"}
    demand = _item("수요 위축", ["r:1:2"])  # category 누락 → business
    liquidity = {**_item("유동성", ["r:1:0"]), "category": "financial"}
    llm = _llm([fx, price, liquidity, demand], [])
    result = analyze_risks("1", "삼성전자", POSTING, llm=llm, retriever=retriever)
    assert [r.title for r in result.risks] == ["가격 경쟁", "수요 위축", "환율 변동", "유동성"]
    assert result.risks[2].description == "환율 5% 변동 시 약 4,351억 원 영향"
