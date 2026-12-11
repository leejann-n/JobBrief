"""브리프 그래프 테스트: FakeLLM + 가짜 뉴스·DART·검색기 + 임시 DB."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from jobbrief.analysis.experience import ExperienceStore
from jobbrief.db.connection import connect
from jobbrief.graph.brief_graph import (
    CompanySelectionRequired,
    make_brief_graph,
    make_brief_id,
    run_brief,
)
from jobbrief.graph.deps import BriefDeps
from jobbrief.graph.render import render_markdown
from jobbrief.graph.state import BriefEvent
from jobbrief.llm.client import LLMOutputError
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.news import NewsItem
from jobbrief.schemas.report import RetrievedChunk

KST = timezone(timedelta(hours=9))
POSTING_TEXT = "가상전자 공정 분석 신입\n자격 요건\n- Python 활용 경험\n마감 2026-12-31"

POSTING_KEY = "채용 공고를 분석하는 HR 전문가"
SNAP_KEY = "취업 준비생에게 회사를 설명하는 기업 분석가"
NEWS_KEY = "기업 동향 브리퍼"
RISK_KEY = "사업보고서를 읽고 지원자에게"
GAP_KEY = "채용 담당자의 눈으로"
KEY_KEY = "면접 직전의 지원자에게"


def _posting_json(company: str = "가상전자") -> str:
    return json.dumps(
        {
            "company_name": company,
            "job_title": "공정 분석",
            "responsibilities": ["데이터 분석"],
            "requirements": [
                {
                    "name": "Python",
                    "category": "hard_skill",
                    "required": True,
                    "evidence_text": "Python 활용 경험",
                }
            ],
            "essay_questions": [],
            "deadline": "2026-12-31",
            "keywords": ["반도체"],
        },
        ensure_ascii=False,
    )


RESPONSES = {
    SNAP_KEY: json.dumps({"summary": "매출이 150조 원입니다.", "talking_points": ["포인트"]}),
    NEWS_KEY: json.dumps(
        {
            "topics": [
                {"category": "business", "headline": "투자", "summary": "요약", "item_ids": ["n1"]}
            ]
        }
    ),
    RISK_KEY: json.dumps(
        {
            "risks": [
                {
                    "title": "환율",
                    "description": "설명",
                    "relevance_to_job": "연결",
                    "chunk_ids": ["2026:1:0"],
                }
            ],
            "business_direction": [],
        }
    ),
    GAP_KEY: json.dumps(
        {
            "gaps": [
                {
                    "requirement": "Python",
                    "strength": "strong",
                    "evidence_experience_ids": ["exp-01"],
                    "reasoning": "프로젝트에서 사용",
                    "suggestion": None,
                }
            ],
            "fit_summary": "적합합니다.",
        }
    ),
    KEY_KEY: json.dumps(
        {
            "company": {"text": "투자를 늘리는 회사입니다.", "basis": ["company", "bogus"]},
            "fit": {"text": "Python 경험이 강점입니다.", "basis": ["gap:Python"]},
            "recent_issue": {"text": "투자 이슈를 꺼내 보세요.", "basis": ["news:1"]},
        }
    ),
}


def _llm(company: str = "가상전자") -> FakeLLMClient:
    return FakeLLMClient({POSTING_KEY: _posting_json(company), **RESPONSES})


class FakeNews:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def search(self, query: str, display: int = 100, start: int = 1, sort: str = "date"):
        if self.fail:
            raise RuntimeError("naver down")
        if query != "가상전자" or start != 1 or sort != "date":
            return []
        return [
            NewsItem(
                title="가상전자 평택 투자 확대",
                description="가상전자가 투자를 늘린다",
                link="https://n.news.naver.com/a",
                originallink="https://media.test/a",
                pub_date=datetime.now(KST) - timedelta(days=1),
            )
        ]


class FakeDart:
    def company(self, corp_code: str) -> dict:
        return {"corp_name": "(주)가상전자", "stock_name": "가상전자"}

    def disclosures(self, corp_code: str, bgn: str, end: str, pblntf_ty: str | None = None):
        return []


class FakeRetriever:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def _chunk(self) -> RetrievedChunk:
        return RetrievedChunk(
            chunk_id="2026:1:0",
            text="환율 변동 위험",
            corp_code="00000001",
            corp_name="가상전자",
            rcept_no="2026",
            rcept_dt="20260310",
            bsns_year=2025,
            section_path="II. 사업의 내용",
            score=0.9,
        )

    def retrieve_risks(self, corp_code: str):
        if self.fail:
            raise RuntimeError("chroma down")
        return [self._chunk()]

    def retrieve_direction(self, corp_code: str):
        return []


def _db(
    path: Path, companies: list[tuple[str, str, str | None]], financials_for: list[str]
) -> None:
    db = connect(path)
    for code, name, stock in companies:
        db.execute(
            "INSERT INTO companies (corp_code, corp_name, stock_code, induty_code) "
            "VALUES (?,?,?,?)",
            (code, name, stock, "264"),
        )
    for code in financials_for:
        for year in (2023, 2024, 2025):
            for sj, acc, nm, amt in [
                ("IS", "ifrs-full_Revenue", "매출액", 150 * 10**12),
                ("IS", "dart_OperatingIncomeLoss", "영업이익", 20 * 10**12),
                ("IS", "ifrs-full_ProfitLoss", "당기순이익", 15 * 10**12),
                ("BS", "ifrs-full_Liabilities", "부채총계", 50 * 10**12),
                ("BS", "ifrs-full_Equity", "자본총계", 100 * 10**12),
            ]:
                db.execute(
                    "INSERT INTO financial_statements VALUES (?,?,?,?,?,?,?,?,?)",
                    (code, year, "11011", "CFS", sj, acc, nm, amt, "KRW"),
                )
    db.commit()
    db.close()


def _deps(tmp_path: Path, llm: FakeLLMClient, **overrides) -> BriefDeps:
    store = ExperienceStore(tmp_path / "exp.json")
    (tmp_path / "exp.json").write_text(
        json.dumps(
            {
                "next_id": 2,
                "experiences": [
                    Experience(id="exp-01", title="공정 불량 예측", skills=["Python"]).model_dump()
                ],
            }
        ),
        encoding="utf-8",
    )
    base = {
        "llm": llm,
        "experience_store": store,
        "briefs_dir": tmp_path / "briefs",
        "news_client": FakeNews(),
        "dart_client": FakeDart(),
        "retriever": FakeRetriever(),
        "conn_factory": lambda: connect(tmp_path / "t.db"),
        "has_index": lambda corp: True,
        "news_days": 60,
    }
    return BriefDeps(**{**base, **overrides})


@pytest.fixture
def listed_db(tmp_path: Path) -> Path:
    _db(tmp_path / "t.db", [("00000001", "가상전자", "000001")], ["00000001"])
    return tmp_path / "t.db"


def test_full_flow_success(
    tmp_path: Path, listed_db: Path, caplog: pytest.LogCaptureFixture
) -> None:
    events: list[BriefEvent] = []
    lock = threading.Lock()

    def on_event(e: BriefEvent) -> None:
        with lock:
            events.append(e)

    llm = _llm()
    deps = _deps(tmp_path, llm, on_event=on_event)
    with caplog.at_level(logging.WARNING):
        brief = run_brief(make_brief_graph(deps), posting_text=POSTING_TEXT)

    assert brief.data_availability == {
        "dart": True,
        "report": True,
        "news": True,
        "experiences": True,
    }
    assert brief.errors == {}
    assert brief.company.available and brief.company.corp_code == "00000001"
    assert brief.news.topics[0].citations[0].ref == "https://media.test/a"
    assert brief.risks[0].citations[0].ref == "2026:1:0"
    assert brief.gaps[0].evidence_experience_ids == ["exp-01"]
    assert set(brief.timings) >= {
        "parse_posting",
        "resolve_company",
        "company_snapshot",
        "news_digest",
        "risk_analysis",
        "gap_analysis",
        "key_summary",
    }
    assert len(llm.calls) == 6  # 공고, 스냅샷, 뉴스, 리스크, 갭, 핵심 요약
    assert brief.key_points is not None
    assert brief.key_points.company.basis == ["company"]  # 없는 근거 ID는 제거
    assert brief.key_points.recent_issue.basis == ["news:1"]
    assert (deps.briefs_dir / f"{brief.id}.json").exists()
    assert not [r for r in caplog.records if "unregistered type" in r.message]

    # 이벤트: 모든 노드가 start 후 done, 완료 이벤트에 섹션 데이터가 실린다
    done = {e.node: e for e in events if e.status == "done"}
    assert {e.node for e in events if e.status == "start"} == set(done)
    assert "company" in done["company_snapshot"].update and "news" in done["news_digest"].update
    assert "brief" in done["assemble_brief"].update

    md = render_markdown(brief)
    sections = [
        md.index(h)
        for h in ("## 핵심 요약", "## 1. 회사 한눈에", "## 2. 요즘", "## 3. 리스크", "## 4. 공고")
    ]
    assert sections == sorted(sections)  # 핵심 요약이 맨 위
    assert "근거: 2장 「투자」" in md and "근거: 4장 「Python」" in md
    assert '요약: "가상전자가 투자를 늘린다"' in md  # 뉴스 각주에 description 앞부분
    assert "[^1]" in md and "https://media.test/a" in md
    assert "dart.fss.or.kr/dsaf001/main.do?rcpNo=2026" in md  # 사업보고서 청크 → 접수번호 링크


def test_unlisted_company_skips_financials_and_risks(tmp_path: Path, listed_db: Path) -> None:
    llm = _llm(company="무명식품")
    deps = _deps(tmp_path, llm)
    brief = run_brief(make_brief_graph(deps), posting_text=POSTING_TEXT)
    assert brief.data_availability["dart"] is False
    assert brief.data_availability["report"] is False
    assert brief.company.available is False and brief.risks == []
    assert brief.gaps and brief.errors == {}  # 나머지는 정상
    assert len(llm.calls) == 3  # 공고, 갭, 핵심 요약(뉴스는 기사가 없어 호출 없음)
    assert brief.key_points.company is None  # 회사 근거가 없으면 항목을 비움
    md = render_markdown(brief)
    assert md.count("데이터 없음") >= 3  # 회사·뉴스·리스크 섹션이 이유를 표시


def test_news_failure_is_recorded_and_brief_still_built(tmp_path: Path, listed_db: Path) -> None:
    deps = _deps(tmp_path, _llm(), news_client=FakeNews(fail=True))
    brief = run_brief(make_brief_graph(deps), posting_text=POSTING_TEXT)
    assert "news_digest" in brief.errors and "naver down" in brief.errors["news_digest"]
    assert brief.data_availability["news"] is False
    assert brief.company.available and brief.risks and brief.gaps
    md = render_markdown(brief)
    assert "## 생성 중 문제" in md and "news_digest" in md


def test_risk_failure_is_isolated(tmp_path: Path, listed_db: Path) -> None:
    deps = _deps(tmp_path, _llm(), retriever=FakeRetriever(fail=True))
    brief = run_brief(make_brief_graph(deps), posting_text=POSTING_TEXT)
    assert "risk_analysis" in brief.errors
    assert brief.data_availability["report"] is False
    assert brief.news.topics and brief.gaps


def test_parse_failure_is_critical(tmp_path: Path, listed_db: Path) -> None:
    deps = _deps(tmp_path, FakeLLMClient(["not json", "still not json"]))
    with pytest.raises(LLMOutputError):
        run_brief(make_brief_graph(deps), posting_text=POSTING_TEXT)


def test_event_callback_errors_do_not_break_graph(tmp_path: Path, listed_db: Path) -> None:
    def broken(event: BriefEvent) -> None:
        raise RuntimeError("ui bug")

    deps = _deps(tmp_path, _llm(), on_event=broken)
    assert run_brief(make_brief_graph(deps), posting_text=POSTING_TEXT).gaps


def test_posting_override_skips_parsing(tmp_path: Path, listed_db: Path) -> None:
    from jobbrief.analysis.posting import parse_posting

    posting = parse_posting(POSTING_TEXT, llm=_llm())
    llm = _llm()
    brief = run_brief(make_brief_graph(_deps(tmp_path, llm)), posting=posting)
    assert len(llm.calls) == 5 and brief.posting == posting  # 스냅샷, 뉴스, 리스크, 갭, 핵심 요약


# ── 회사 후보 interrupt ──
@pytest.fixture
def ambiguous_db(tmp_path: Path) -> Path:
    _db(
        tmp_path / "t.db",
        [("00000001", "가상전자", "000001"), ("00000002", "가상전자", "000002")],
        ["00000001", "00000002"],
    )
    return tmp_path / "t.db"


def test_ambiguous_candidates_interrupt_then_resume(tmp_path: Path, ambiguous_db: Path) -> None:
    seen: list[dict] = []

    def choose(request: dict) -> str | None:
        seen.append(request)
        return "00000002"

    llm = _llm()
    brief = run_brief(
        make_brief_graph(_deps(tmp_path, llm)), posting_text=POSTING_TEXT, choose=choose
    )
    assert brief.company.corp_code == "00000002"
    assert [c["corp_code"] for c in seen[0]["candidates"]] == ["00000001", "00000002"]
    posting_calls = [c for c in llm.calls if POSTING_KEY in c[0]]
    assert len(posting_calls) == 1  # 재개해도 공고 파싱은 다시 하지 않는다


def test_ambiguous_without_choose_raises(tmp_path: Path, ambiguous_db: Path) -> None:
    with pytest.raises(CompanySelectionRequired) as exc:
        run_brief(make_brief_graph(_deps(tmp_path, _llm())), posting_text=POSTING_TEXT)
    assert len(exc.value.payload["candidates"]) == 2


def test_choosing_none_means_no_dart(tmp_path: Path, ambiguous_db: Path) -> None:
    brief = run_brief(
        make_brief_graph(_deps(tmp_path, _llm())),
        posting_text=POSTING_TEXT,
        choose=lambda request: None,
    )
    assert brief.data_availability["dart"] is False and brief.gaps


def test_corp_code_override_skips_search(tmp_path: Path, ambiguous_db: Path) -> None:
    brief = run_brief(
        make_brief_graph(_deps(tmp_path, _llm())),
        posting_text=POSTING_TEXT,
        corp_code_override="00000001",
    )
    assert brief.company.corp_code == "00000001"


# ── on-demand 적재 ──
def test_on_demand_ingest_and_index(tmp_path: Path) -> None:
    _db(tmp_path / "t.db", [("00000001", "가상전자", "000001")], [])  # 재무 없음
    calls: list[str] = []

    def ensure_financials(corp: str) -> None:
        calls.append(f"fin:{corp}")
        _db_rows = connect(tmp_path / "t.db")
        for year in (2025,):
            for sj, acc, nm, amt in [
                ("IS", "ifrs-full_Revenue", "매출액", 150 * 10**12),
                ("IS", "dart_OperatingIncomeLoss", "영업이익", 20 * 10**12),
            ]:
                _db_rows.execute(
                    "INSERT INTO financial_statements VALUES (?,?,?,?,?,?,?,?,?)",
                    (corp, year, "11011", "CFS", sj, acc, nm, amt, "KRW"),
                )
        _db_rows.commit()
        _db_rows.close()

    deps = _deps(
        tmp_path,
        _llm(),
        has_index=lambda corp: False,
        ensure_financials=ensure_financials,
        ensure_index=lambda corp: calls.append(f"idx:{corp}"),
    )
    brief = run_brief(make_brief_graph(deps), posting_text=POSTING_TEXT)
    assert calls == ["fin:00000001", "idx:00000001"]
    assert brief.company.available


def test_no_ingest_skips_loading(tmp_path: Path) -> None:
    _db(tmp_path / "t.db", [("00000001", "가상전자", "000001")], [])
    calls: list[str] = []
    deps = _deps(tmp_path, _llm(), has_index=lambda corp: False)  # ensure_*가 None
    brief = run_brief(make_brief_graph(deps), posting_text=POSTING_TEXT)
    assert calls == [] and brief.company.available is False


def test_ingest_failure_is_recorded_not_fatal(tmp_path: Path, listed_db: Path) -> None:
    def boom(corp: str) -> None:
        raise RuntimeError("dart down")

    deps = _deps(tmp_path, _llm(), has_index=lambda corp: False, ensure_index=boom)
    brief = run_brief(make_brief_graph(deps), posting_text=POSTING_TEXT)
    assert "dart down" in brief.errors["prepare_company_data.index"]
    assert brief.gaps


# ── 각주 상한 ──
def test_markdown_limits_footnotes_but_json_keeps_all(tmp_path: Path, listed_db: Path) -> None:
    brief = run_brief(make_brief_graph(_deps(tmp_path, _llm())), posting_text=POSTING_TEXT)
    # 인용 5개짜리 주제로 바꾼다(JSON에는 전부 남아야 한다)
    five = [
        Citation(source_type="news", title=f"기사{i}", ref=f"https://media.test/{i}")
        for i in range(5)
    ]
    topic = brief.news.topics[0].model_copy(update={"citations": five})
    brief = brief.model_copy(update={"news": brief.news.model_copy(update={"topics": [topic]})})
    md = render_markdown(brief)
    assert "[^1][^2][^3] 외 2건" in md
    assert "https://media.test/3" not in md and "https://media.test/2" in md  # 각주 3개만
    assert len(brief.news.topics[0].citations) == 5
    assert "https://media.test/4" in brief.model_dump_json()  # JSON에는 전체


# ── 보조 ──
def test_make_brief_id_slug() -> None:
    now = datetime(2026, 12, 11)
    assert make_brief_id("(주)삼성전자", "반도체 공정/데이터 분석 (신입)", now) == (
        "삼성전자-반도체-공정-데이터-분석-신입-20261211"
    )
    assert make_brief_id("", "", now) == "brief-20261211"


def test_empty_experience_db_flagged(tmp_path: Path, listed_db: Path) -> None:
    deps = _deps(tmp_path, _llm())
    (tmp_path / "exp.json").write_text('{"next_id": 1, "experiences": []}', encoding="utf-8")
    brief = run_brief(make_brief_graph(deps), posting_text=POSTING_TEXT)
    assert brief.data_availability["experiences"] is False
    assert "경험 DB가 비어" in render_markdown(brief)


def test_state_connection_is_closed(tmp_path: Path, listed_db: Path) -> None:
    opened: list[sqlite3.Connection] = []

    def factory() -> sqlite3.Connection:
        conn = connect(listed_db)
        opened.append(conn)
        return conn

    run_brief(
        make_brief_graph(_deps(tmp_path, _llm(), conn_factory=factory)), posting_text=POSTING_TEXT
    )
    assert opened
    for conn in opened:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("select 1")
