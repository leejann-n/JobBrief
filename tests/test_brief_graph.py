"""브리프 그래프 테스트: FakeLLM + 가짜 DART·검색기 + 임시 DB."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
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
from jobbrief.schemas.report import RetrievedChunk

KST = timezone(timedelta(hours=9))
DISCLOSURE = "주요사항보고서(유상증자결정)"
RCEPT_NO = "20261201000001"
POSTING_TEXT = "가상전자 공정 분석 신입\n자격 요건\n- Python 활용 경험\n마감 2026-12-31"

POSTING_KEY = "채용 공고를 분석하는 HR 전문가"
SNAP_KEY = "취업 준비생에게 회사를 설명하는 기업 분석가"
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
            "recent_issue": {"text": "환율 이슈를 꺼내 보세요.", "basis": ["risk:1", "disc:1"]},
        }
    ),
}


def _llm(company: str = "가상전자") -> FakeLLMClient:
    return FakeLLMClient({POSTING_KEY: _posting_json(company), **RESPONSES})


class FakeDart:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def disclosures(self, corp_code: str, bgn: str, end: str, pblntf_ty: str | None = None):
        if self.fail:
            raise RuntimeError("dart down")
        return [
            {
                "report_nm": DISCLOSURE,
                "rcept_dt": f"{datetime.now(KST) - timedelta(days=3):%Y%m%d}",
                "rcept_no": RCEPT_NO,
                "flr_nm": "가상전자",
            }
        ]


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

    def chunks_by_id(self, chunk_ids):
        return {cid: self._chunk() for cid in chunk_ids}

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
    assert [d.rcept_no for d in brief.news.disclosures] == [RCEPT_NO] and brief.news.topics == []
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
    assert len(llm.calls) == 5  # 공고, 스냅샷, 리스크, 갭, 핵심 요약 (공시 목록은 LLM 없음)
    assert brief.key_points is not None
    assert brief.key_points.company.basis == ["company"]  # 없는 근거 ID는 제거
    assert brief.key_points.recent_issue.basis == ["risk:1", "disc:1"]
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
    head = md[: md.index("## 1. 회사 한눈에")]
    assert "근거" not in head and not re.search(r"\d장", md)  # 근거는 각주 번호로만
    issue = next(x for x in head.splitlines() if x.startswith("- **면접에서 쓸 최근 이슈**"))
    numbers = re.findall(r"\[\^(\d+)\]", issue)
    assert len(numbers) == 2  # 리스크(사업보고서) + 공시
    lines = [x for n in numbers for x in md.splitlines() if x.startswith(f"[^{n}]:")]
    assert "[사업보고서]" in lines[0] and f"[공시] {DISCLOSURE}" in lines[1]
    assert "내 경험 DB exp-01" in md
    assert f"[{DISCLOSURE}](https://dart.fss.or.kr/dsaf001/main.do?rcpNo={RCEPT_NO})" in md
    assert "뉴스" not in md
    assert "[^1]" in md
    assert "dart.fss.or.kr/dsaf001/main.do?rcpNo=2026" in md  # 사업보고서 청크 → 접수번호 링크


def test_risk_verification_node_runs_between_risks_and_gap_when_enabled(
    tmp_path: Path, listed_db: Path
) -> None:
    verifier_key = "교정하는 편집자"
    responses = {
        **RESPONSES,
        RISK_KEY: json.dumps(
            {
                "risks": [
                    {
                        "title": "환율",
                        "description": (
                            "환율 변동이 매출에 영향을 줄 수 있다고 밝혔다. 또한 수요가 줄 것이다."
                        ),
                        "relevance_to_job": "연결",
                        "chunk_ids": ["2026:1:0"],
                    }
                ],
                "business_direction": [],
            }
        ),
        verifier_key: json.dumps(
            {
                "items": [
                    {
                        "ref": "r1",
                        "verdict": "trim",
                        "delete_spans": [
                            {
                                "field": "description",
                                "text": " 또한 수요가 줄 것이다.",
                                "problem": "addition",
                            }
                        ],
                        "reason": "청크에 없음",
                    }
                ]
            }
        ),
    }
    llm = FakeLLMClient({POSTING_KEY: _posting_json(), **responses})
    deps = _deps(tmp_path, llm, verify_risks=True)
    brief = run_brief(make_brief_graph(deps), posting_text=POSTING_TEXT)
    assert brief.errors == {}
    assert brief.risks[0].description == "환율 변동이 매출에 영향을 줄 수 있다고 밝혔다."
    assert brief.risk_verification.ran
    assert brief.risk_verification.items[0].action == "trimmed"
    assert "verify_risks" in brief.timings
    assert len(llm.calls) == 6  # 기본 5회 + 검증 1회
    # 갭 분석 입력에는 검증된 설명이 들어간다
    gap_user = next(u for s, u in llm.calls if GAP_KEY in s)
    assert "또한 수요가 줄 것이다" not in gap_user


def test_risk_verification_is_off_by_default(tmp_path: Path, listed_db: Path) -> None:
    llm = _llm()
    brief = run_brief(make_brief_graph(_deps(tmp_path, llm)), posting_text=POSTING_TEXT)
    assert not brief.risk_verification.ran and len(llm.calls) == 5


class SlowDart(FakeDart):
    """공시 조회가 느린 가짜(갭이 공시 가지를 기다리지 않는지 보는 용도)."""

    def disclosures(self, *args, **kwargs):
        time.sleep(0.8)
        return super().disclosures(*args, **kwargs)


class SlowRetriever(FakeRetriever):
    """리스크 검색이 조금 느린 가짜(갭이 리스크를 기다리는지 보는 용도)."""

    def retrieve_risks(self, corp_code: str):
        time.sleep(0.3)
        return super().retrieve_risks(corp_code)


def test_gap_starts_before_slow_disclosures_finish_but_after_risks(
    tmp_path: Path, listed_db: Path
) -> None:
    stamps: dict[tuple[str, str], float] = {}
    lock = threading.Lock()

    def on_event(e: BriefEvent) -> None:
        with lock:
            stamps[(e.node, e.status)] = time.perf_counter()

    deps = _deps(
        tmp_path, _llm(), dart_client=SlowDart(), retriever=SlowRetriever(), on_event=on_event
    )
    brief = run_brief(make_brief_graph(deps), posting_text=POSTING_TEXT)

    news_done = stamps[("news_digest", "done")]
    # 갭은 느린 공시 가지가 끝나기 전에 시작한다(LangGraph 단계 동기화에 묶이지 않는다)
    assert stamps[("gap_analysis", "start")] < news_done
    # 하지만 스냅샷·리스크·경험 불러오기는 기다린다
    for prerequisite in ("company_snapshot", "risk_analysis", "load_experiences"):
        assert stamps[("gap_analysis", "start")] >= stamps[(prerequisite, "done")]
    # 핵심 요약은 공시 가지와 갭이 모두 끝난 뒤에 시작한다
    assert stamps[("key_summary", "start")] >= max(news_done, stamps[("gap_analysis", "done")])
    # 가지로 나눠도 결과·이력·오류 기록은 그대로다
    assert brief.news.disclosures and brief.company.available and brief.risks and brief.gaps
    assert brief.errors == {} and brief.key_points is not None
    assert set(brief.timings) >= {"news_digest", "company_snapshot", "gap_analysis"}


def test_unlisted_company_skips_financials_and_risks(tmp_path: Path, listed_db: Path) -> None:
    llm = _llm(company="무명식품")
    deps = _deps(tmp_path, llm)
    brief = run_brief(make_brief_graph(deps), posting_text=POSTING_TEXT)
    assert brief.data_availability["dart"] is False
    assert brief.data_availability["report"] is False
    assert brief.company.available is False and brief.risks == []
    assert brief.gaps and brief.errors == {}  # 나머지는 정상
    assert len(llm.calls) == 3  # 공고, 갭, 핵심 요약
    assert brief.key_points.company is None  # 회사 근거가 없으면 항목을 비움
    assert brief.news.disclosures == []
    md = render_markdown(brief)
    assert md.count("데이터 없음") >= 3  # 회사·공시·리스크 섹션이 이유를 표시


def test_disclosure_failure_is_recorded_and_brief_still_built(
    tmp_path: Path, listed_db: Path
) -> None:
    deps = _deps(tmp_path, _llm(), dart_client=FakeDart(fail=True))
    brief = run_brief(make_brief_graph(deps), posting_text=POSTING_TEXT)
    assert "news_digest" in brief.errors and "dart down" in brief.errors["news_digest"]
    assert brief.data_availability["news"] is False
    assert brief.company.available and brief.risks and brief.gaps
    md = render_markdown(brief)
    assert "## 생성 중 문제" in md and "news_digest" in md


def test_risk_failure_is_isolated(tmp_path: Path, listed_db: Path) -> None:
    deps = _deps(tmp_path, _llm(), retriever=FakeRetriever(fail=True))
    brief = run_brief(make_brief_graph(deps), posting_text=POSTING_TEXT)
    assert "risk_analysis" in brief.errors
    assert brief.data_availability["report"] is False
    assert brief.news.disclosures and brief.gaps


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
    assert len(llm.calls) == 4 and brief.posting == posting  # 스냅샷, 리스크, 갭, 핵심 요약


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
    # 인용 5개짜리 리스크로 바꾼다(JSON에는 전부 남아야 한다)
    five = [
        Citation(source_type="business_report", title=f"섹션{i}", ref=f"9000{i}:1:{i}")
        for i in range(5)
    ]
    risk = brief.risks[0].model_copy(update={"citations": five})
    brief = brief.model_copy(update={"risks": [risk], "key_points": None})
    md = render_markdown(brief)
    assert "[^1][^2][^3] 외 2건" in md
    assert "rcpNo=90003" not in md and "rcpNo=90002" in md  # 각주 3개만
    assert len(brief.risks[0].citations) == 5
    assert "90004:1:4" in brief.model_dump_json()  # JSON에는 전체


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
    md = render_markdown(brief)
    assert "경험 DB가 비어 있어 모든 역량이 '부족'으로" in md
    # 갭 표기는 화면과 같은 충족·일부·부족
    assert "| 부족 |" in md and not re.search(r"\| (강함|부분|없음) \|", md)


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
