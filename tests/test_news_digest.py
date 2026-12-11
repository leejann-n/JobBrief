"""공시 분류와 build_news_digest 테스트(FakeLLM, 가짜 클라이언트)."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

from jobbrief.analysis.disclosures import classify_disclosure, select_disclosures
from jobbrief.analysis.news import build_news_digest, format_news_lines
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.news import NewsItem

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=KST)


# ---------- 공시 ----------
def _row(nm: str, dt: str = "20261205", no: str = "20261205000001", flr: str = "회사") -> dict:
    return {"report_nm": nm, "rcept_dt": dt, "rcept_no": no, "flr_nm": flr}


def test_classify_priorities() -> None:
    assert classify_disclosure("임원ㆍ주요주주특정증권등소유상황보고서") is None
    assert classify_disclosure("주식등의대량보유상황보고서(일반)") is None
    assert classify_disclosure("특수관계인과의보험거래") is None
    assert classify_disclosure("분기보고서 (2026.09)") == "low"
    assert classify_disclosure("주요사항보고서(유상증자결정)") == "high"
    assert classify_disclosure("영업(잠정)실적(공정공시)  ") == "high"
    assert classify_disclosure("기업설명회(IR)개최") == "normal"


def test_select_orders_by_priority_and_dedups_same_day() -> None:
    rows = [
        _row("분기보고서 (2026.09)", no="1"),
        _row("영업(잠정)실적(공정공시)", dt="20261201", no="2"),
        _row("영업(잠정)실적(공정공시)", dt="20261201", no="3"),  # 같은 날 같은 제목
        _row("임원ㆍ주요주주특정증권등소유상황보고서", no="4"),
    ]
    out = select_disclosures(rows)
    assert [d.rcept_no for d in out] == ["2", "1"]
    assert out[0].priority == "high" and out[1].priority == "low"
    assert out[0].url.endswith("rcpNo=2")


def test_correction_drops_original() -> None:
    rows = [
        _row("주요사항보고서(유상증자결정)", dt="20261201", no="1"),
        _row("[기재정정]주요사항보고서(유상증자결정)", dt="20261203", no="2"),
    ]
    assert [d.rcept_no for d in select_disclosures(rows)] == ["2"]


def test_limit() -> None:
    rows = [_row(f"기타경영사항{i}", dt=f"202612{i:02d}", no=str(i)) for i in range(1, 20)]
    assert len(select_disclosures(rows, limit=5)) == 5


# ---------- 다이제스트 ----------
class FakeNews:
    def __init__(self, items: list[NewsItem]) -> None:
        self.items = items

    def search(self, query: str, display: int = 100, start: int = 1, sort: str = "date"):
        return list(self.items) if (query == "테스트전자" and start == 1 and sort == "date") else []


class FakeDart:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    def company(self, corp_code: str) -> dict:
        return {"corp_name": "(주)테스트전자", "stock_name": "테스트전자"}

    def disclosures(self, corp_code: str, bgn: str, end: str, pblntf_ty: str | None = None):
        return self.rows


def _news(title: str, days_ago: int, link: str) -> NewsItem:
    return NewsItem(
        title=title,
        description=f"{title} 요약",
        link="https://n.news.naver.com/z",
        originallink=link,
        pub_date=NOW - timedelta(days=days_ago),
    )


def _digest(response: dict, *, news=None, dart=True, corp_code: str | None = "00000001"):
    news = (
        news
        if news is not None
        else [
            _news("테스트전자 평택 투자 확대", 1, "https://media.test/a"),
            _news("테스트전자 노조 파업 돌입", 2, ""),  # originallink 비어 있음 → link로 대체
        ]
    )
    llm = FakeLLMClient([json.dumps(response, ensure_ascii=False)])
    rows = [_row("영업(잠정)실적(공정공시)", dt="20261208", no="20261208000009")]
    digest = build_news_digest(
        "테스트전자",
        corp_code,
        llm=llm,
        news_client=FakeNews(news),
        dart_client=FakeDart(rows) if dart else None,
        days=60,
        now=NOW,
    )
    return digest.topics, llm


def test_ids_become_citations_with_originallink_fallback() -> None:
    topics, llm = _digest(
        {
            "topics": [
                {
                    "category": "business",
                    "headline": "투자",
                    "summary": "요약1",
                    "item_ids": ["n1", "d1"],
                },
                {
                    "category": "people_org",
                    "headline": "노조",
                    "summary": "요약2",
                    "item_ids": ["n2"],
                },
            ]
        }
    )
    assert len(topics) == 2
    by_type = {c.source_type: c for c in topics[0].citations}
    assert by_type["news"].ref == "https://media.test/a"
    assert by_type["disclosure"].ref == "20261208000009"
    assert topics[1].citations[0].ref == "https://n.news.naver.com/z"  # link 대체
    assert "[n1]" in llm.calls[0][1] and "[d1]" in llm.calls[0][1]


def test_invalid_ids_and_unsupported_topics_removed() -> None:
    topics, _ = _digest(
        {
            "topics": [
                {
                    "category": "business",
                    "headline": "a",
                    "summary": "b",
                    "item_ids": ["n1", "n99", "x"],
                },
                {
                    "category": "finance",
                    "headline": "근거 없음",
                    "summary": "b",
                    "item_ids": ["n77"],
                },
                {"category": "other", "headline": "빈 ID", "summary": "b", "item_ids": []},
            ]
        }
    )
    assert [t.headline for t in topics] == ["a"]
    assert len(topics[0].citations) == 1


def test_unknown_category_becomes_other_and_topics_capped() -> None:
    many = [
        {"category": "weird", "headline": f"h{i}", "summary": "s", "item_ids": ["n1"]}
        for i in range(9)
    ]
    topics, _ = _digest({"topics": many})
    assert len(topics) == 6 and topics[0].category == "other"


def test_no_news_no_disclosures_returns_empty_without_llm_call() -> None:
    llm = FakeLLMClient([])
    out = build_news_digest("테스트전자", None, llm=llm, news_client=FakeNews([]), days=60, now=NOW)
    assert out.topics == [] and llm.calls == []
    assert out.news_from is None and out.covered_days is None


def test_unlisted_company_uses_news_only() -> None:
    topics, llm = _digest(
        {"topics": [{"category": "business", "headline": "h", "summary": "s", "item_ids": ["n1"]}]},
        dart=False,
        corp_code=None,
    )
    assert len(topics) == 1
    assert "[d1]" not in llm.calls[0][1]


def test_format_news_lines_empty() -> None:
    assert format_news_lines([]) == "(없음)"


def test_disclosure_only_when_no_news() -> None:
    llm = FakeLLMClient(
        [
            json.dumps(
                {
                    "topics": [
                        {
                            "category": "finance",
                            "headline": "실적",
                            "summary": "s",
                            "item_ids": ["d1"],
                        }
                    ]
                }
            )
        ]
    )
    rows = [_row("영업(잠정)실적(공정공시)", dt="20261208", no="20261208000009")]
    out = build_news_digest(
        "테스트전자",
        "1",
        llm=llm,
        news_client=FakeNews([]),
        dart_client=FakeDart(rows),
        days=60,
        now=NOW,
    )
    assert out.topics[0].citations[0].source_type == "disclosure"
    assert out.topics[0].citations[0].date == date(2026, 12, 8).isoformat()


def test_truncated_json_is_retried_not_treated_as_empty() -> None:
    first = '{"category": "business", "headline": "h", "summary": "s", "item_ids": ["n1"]}'
    truncated = '{\n "topics": [\n  ' + first + ',\n  {"category": "ri'
    good = json.dumps(
        {"topics": [{"category": "business", "headline": "h", "summary": "s", "item_ids": ["n1"]}]}
    )
    llm = FakeLLMClient([truncated, good])
    out = build_news_digest(
        "테스트전자",
        None,
        llm=llm,
        news_client=FakeNews([_news("테스트전자 투자", 1, "https://media.test/a")]),
        days=60,
        now=NOW,
    )
    assert len(out.topics) == 1 and len(llm.calls) == 2


def test_digest_reports_actual_coverage_period() -> None:
    news = [
        _news("테스트전자 최근 소식", 1, "https://media.test/a"),
        _news("테스트전자 3주 전 소식", 21, "https://media.test/b"),
    ]
    llm = FakeLLMClient(
        [
            json.dumps(
                {
                    "topics": [
                        {"category": "other", "headline": "h", "summary": "s", "item_ids": ["n1"]}
                    ]
                }
            )
        ]
    )
    out = build_news_digest(
        "테스트전자", None, llm=llm, news_client=FakeNews(news), days=60, now=NOW
    )
    assert out.requested_days == 60 and out.news_count == 2
    assert out.news_to == date(2026, 12, 10) and out.news_from == date(2026, 11, 20)
    assert out.covered_days == 21
