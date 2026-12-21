"""UI 테스트: 러너(이벤트 큐·interrupt 재개), 경험 편집 변환, AppTest 화면 렌더.

외부 API·LLM은 쓰지 않는다(test_brief_graph의 가짜 LLM·DB 재사용).
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.analysis.experience import ExperienceStore
from jobbrief.config import get_settings
from jobbrief.graph.state import BriefEvent
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.documents import DocumentsResult, QuestionInterpretation
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.posting import EssayQuestion
from jobbrief.ui import runner, state
from jobbrief.ui.components import company_missing_reason
from jobbrief.ui.experience_editor import experiences_to_frame, frame_to_experiences
from jobbrief.ui.runner import BriefRun, view_from_brief
from jobbrief.ui.tab_documents import question_label
from test_brief_graph import POSTING_TEXT, _db, _deps, _llm

APP = str(Path(__file__).parents[1] / "src" / "jobbrief" / "ui" / "app.py")


@pytest.fixture
def listed_db(tmp_path: Path) -> Path:
    _db(tmp_path / "t.db", [("00000001", "가상전자", "000001")], ["00000001"])
    return tmp_path / "t.db"


@pytest.fixture
def ambiguous_db(tmp_path: Path) -> Path:
    _db(
        tmp_path / "t.db",
        [("00000001", "가상전자", "000001"), ("00000002", "가상전자", "000002")],
        ["00000001", "00000002"],
    )
    return tmp_path / "t.db"


def _wait(run: BriefRun, timeout: float = 20.0) -> list[BriefEvent]:
    """실행이 끝날 때까지 큐를 비우며 이벤트를 모은다(UI의 펌프 루프와 같은 방식)."""
    seen: list[BriefEvent] = []
    original = run.apply

    def spy(event: BriefEvent) -> None:
        seen.append(event)
        original(event)

    run.apply = spy  # type: ignore[method-assign]
    deadline = time.time() + timeout
    while (run.running or not run.sink.events.empty()) and time.time() < deadline:
        if not run.drain():
            time.sleep(0.02)
    run.drain()
    assert not run.running, "실행이 제때 끝나지 않았습니다"
    return seen


# ── 러너 ──
def test_runner_streams_sections_in_order(tmp_path: Path, listed_db: Path) -> None:
    run = runner.new_run(_deps(tmp_path, _llm()))
    runner.start(run, POSTING_TEXT)
    events = _wait(run)
    done = [e.node for e in events if e.status == "done"]
    assert done.index("key_summary") > done.index("gap_analysis") > done.index("company_snapshot")
    assert done.index("company_snapshot") > done.index("prepare_company_data")
    view = run.view
    assert all(view.ready(s) for s in runner.SECTION_NODES)
    assert view.company and view.company.available and view.news and view.news.disclosures
    assert view.gaps and view.key_points and view.posting
    assert run.step and run.step.brief and run.step.brief.id
    assert view.data_availability == run.step.brief.data_availability
    assert run.prepare_was_fast and not run.preparing


def test_runner_company_choice_interrupt_and_resume(tmp_path: Path, ambiguous_db: Path) -> None:
    llm = _llm()
    run = runner.new_run(_deps(tmp_path, llm))
    runner.start(run, POSTING_TEXT)
    _wait(run)
    assert run.step and run.step.brief is None and run.step.request
    assert [c["corp_code"] for c in run.step.request["candidates"]] == ["00000001", "00000002"]
    assert not run.view.ready("company")  # 선택 전에는 아직 섹션이 없다
    runner.resume(run, "00000002")
    _wait(run)
    assert run.step and run.step.brief and run.step.brief.company.corp_code == "00000002"
    assert len([c for c in llm.calls if "채용 공고를 분석하는 HR 전문가" in c[0]]) == 1


def test_runner_choose_none_means_no_dart(tmp_path: Path, ambiguous_db: Path) -> None:
    run = runner.new_run(_deps(tmp_path, _llm()))
    runner.start(run, POSTING_TEXT)
    _wait(run)
    runner.resume(run, None)
    _wait(run)
    assert run.step and run.step.brief and not run.step.brief.data_availability["dart"]
    assert not run.view.data_availability["dart"]
    assert run.step.brief.company_resolution == "user_none"
    assert run.view.company_resolution == "user_none"
    assert "해당 없음" in (company_missing_reason(run.view) or "")


def test_runner_failure_is_friendly(tmp_path: Path, listed_db: Path) -> None:
    from jobbrief.llm.fake import FakeLLMClient

    run = runner.new_run(_deps(tmp_path, FakeLLMClient(["not json", "still not json"])))
    runner.start(run, POSTING_TEXT)
    _wait(run)
    assert run.failure == runner.FRIENDLY_ERROR and run.step is None


def test_prepare_notice_flags(tmp_path: Path, listed_db: Path) -> None:
    run = runner.new_run(_deps(tmp_path, _llm()))
    run.apply(BriefEvent(node="prepare_company_data", status="start"))
    assert run.preparing and not run.prepare_was_fast
    run.apply(BriefEvent(node="prepare_company_data", status="done", seconds=160.0))
    assert not run.preparing and not run.prepare_was_fast
    run.apply(BriefEvent(node="prepare_company_data", status="done", seconds=0.2))
    assert run.prepare_was_fast


# ── 경험 편집 ──
def test_experience_frame_roundtrip_and_new_row_ids(tmp_path: Path) -> None:
    store = ExperienceStore(tmp_path / "exp.json")
    first = [Experience(id="exp-01", title="A", skills=["Python", "SQL"], actions=["x", "y"])]
    store.save(first)
    original = store.load()
    frame = experiences_to_frame(original)
    assert frame.loc[0, "skills"] == "Python, SQL" and frame.loc[0, "actions"] == "x\ny"
    frame.loc[len(frame)] = {**{c: "" for c in frame.columns}, "title": "새 경험", "type": "bogus"}
    items = frame_to_experiences(frame, original)
    assert items[0].skills == ["Python", "SQL"] and items[0].actions == ["x", "y"]
    assert items[1].id == "" and items[1].type == "other"  # 잘못된 type은 other
    saved = store.save(items)
    assert [e.id for e in saved] == ["exp-01", "exp-02"]
    store.save([saved[0], saved[1].model_copy(update={"id": ""})])  # 삭제 후 재추가해도
    assert store.load()[1].id == "exp-03"  # 쓴 id는 재사용하지 않는다


# ── 화면(AppTest) ──
@pytest.fixture
def user_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "user"
    path.mkdir()
    monkeypatch.setattr(state, "user_dir", lambda: path)
    return path


@pytest.fixture
def brief(tmp_path: Path, listed_db: Path) -> JobBrief:
    run = runner.new_run(_deps(tmp_path, _llm()))
    runner.start(run, POSTING_TEXT)
    _wait(run)
    assert run.step and run.step.brief
    return run.step.brief


def _texts(elements) -> str:
    return "\n".join(str(getattr(e, "value", "")) for e in elements)


def test_app_without_brief_guides_to_analysis_tab(user_dir: Path) -> None:
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert len(at.tabs) == 5  # 분석·서류·면접·내 경험·뉴스 검색
    infos = [m.value for m in at.markdown if "jb-notebox-info" in m.value]
    assert sum("분석 탭" in v for v in infos) == 2  # 서류·면접 탭 둘 다 안내


def test_app_renders_brief_sections_and_header(user_dir: Path, brief: JobBrief) -> None:
    at = AppTest.from_file(APP, default_timeout=30)
    at.session_state["brief"] = brief
    at.run()
    assert not at.exception
    md = _texts(at.markdown)
    assert "머리기사 · 꼭 기억할 3가지" in md and "투자를 늘리는 회사입니다." in md
    for heading in ("회사 한눈에 보기", "공시 단신", "리스크와 사업 방향", "나와의 거리"):
        assert heading in md
    assert (
        ">주요사항보고서(유상증자결정)</a>" in md and "https://dart.fss.or.kr/" in md
    )  # 공시 목록
    assert "DART 공시" in md and "뉴스 기준" not in md
    assert "적합합니다." in md  # 칼럼 아래 접기의 적합도 요약
    assert [t.label for t in at.tabs] == [
        "1면 · 분석",
        "2면 · 서류 준비",
        "3면 · 면접 준비",
        "4면 · 내 경험",
        "뉴스 검색",
    ]
    assert md.count("현재 브리프: 가상전자 / 공정 분석") == 2  # 서류·면접 탭 상단
    assert "THE JOBBRIEF" in md and "가상전자 · 공정 분석" in md  # 제호와 회사 줄


def test_headline_uses_footnotes_and_source_list(user_dir: Path, brief: JobBrief) -> None:
    at = AppTest.from_file(APP, default_timeout=30)
    at.session_state["brief"] = brief
    at.run()
    md = _texts(at.tabs[0].markdown)

    assert "가상전자 공정 분석, 지원 전에 읽을 세 가지" in md
    tags = [md.index(t) for t in ("자소서에 쓰기", "면접 대비", "보완할 점")]
    assert tags == sorted(tags)
    used = set(re.findall(r'href="#jb-fn(\d+)"', md))
    listed = set(re.findall(r'id="jb-fn(\d+)"', md))
    assert used and used == listed  # 본문 번호마다 출처 목록 항목이 있다
    sources = md[md.index('class="jb-sources"') :]
    assert "[공시] 주요사항보고서(유상증자결정)" in sources and "원문 보기" in sources
    assert "내 경험 DB 삭제된 경험" in sources  # 경험 DB가 비어 있어도 ID는 안 보인다
    assert not re.search(r"\d장", md)


def test_posting_input_is_folded_once_a_brief_exists(user_dir: Path, brief: JobBrief) -> None:
    for current, expanded in ((None, True), (brief, False)):
        at = AppTest.from_file(APP, default_timeout=30)
        if current:
            at.session_state["brief"] = current
        at.run()
        [form] = [e for e in at.tabs[0].expander if e.label == "새 공고 분석하기"]
        assert form.proto.expanded is expanded
        assert [t.label for t in form.text_area] == ["채용 공고 텍스트"]


@pytest.mark.parametrize(
    ("text", "limit", "expected"),
    [
        ("지원 동기와 입사 후 목표를 서술하시오.", 700, "q1 · 지원 동기와 입사 후 목표 (700자)"),
        ("1. 협업 경험을 작성해 주세요. (500자 이내)", None, "q1 · 협업 경험"),
        (
            "당사를 지원한 이유와 입사 후 회사에서 이루고 싶은 꿈을 기술하십시오.",
            700,
            "q1 · 당사를 지원한 이유와 입사 후 회사에서… (700자)",
        ),
    ],
)
def test_question_label_shows_short_summary_and_limit(
    text: str, limit: int | None, expected: str
) -> None:
    assert question_label(EssayQuestion(id="q1", text=text, char_limit=limit)) == expected


def test_sidebar_shows_key_status_as_words(user_dir: Path) -> None:
    at = AppTest.from_file(APP, default_timeout=30).run()
    side = _texts(at.sidebar.markdown)

    assert "설정됨" in side or "없음" in side
    assert "✅" not in side and "❌" not in side
    assert "JobBrief" not in _texts(at.sidebar.header)


def test_ai_notice_only_on_analysis_documents_and_interview_tabs(user_dir: Path) -> None:
    at = AppTest.from_file(APP, default_timeout=30).run()

    notices = ["AI가 작성" in _texts(tab.markdown) for tab in at.tabs]
    assert notices == [True, True, True, False, False]


def test_demo_label_follows_setting(user_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for value, expected in (("false", False), ("true", True)):
        monkeypatch.setenv("DEMO_LABEL", value)
        get_settings.cache_clear()
        at = AppTest.from_file(APP, default_timeout=30).run()
        assert ("가상 공고 · 예시 화면" in _texts(at.markdown)) is expected
    get_settings.cache_clear()


def test_switching_brief_loads_its_saved_documents(user_dir: Path, brief: JobBrief) -> None:
    question = EssayQuestion(id="q1", text="지원 동기를 쓰시오", char_limit=700)
    with_q = brief.model_copy(
        update={"posting": brief.posting.model_copy(update={"essay_questions": [question]})}
    )
    result = DocumentsResult(
        brief_id=with_q.id,
        interpretations=[QuestionInterpretation(question_id="q1", intent="저장된-의도-문구")],
    )
    state.save_documents(result, [question], [], with_q)
    other = with_q.model_copy(update={"id": "다른-브리프-20260101"})

    at = AppTest.from_file(APP, default_timeout=30)
    at.session_state["brief"] = with_q
    at.run()
    assert "저장된-의도-문구" in _texts(at.markdown)
    at.session_state["brief"] = other  # 브리프를 바꾸면 그 브리프의 결과(없음)로 바뀐다
    at.run()
    assert "저장된-의도-문구" not in _texts(at.markdown)
    assert any("저장된 서류 준비 결과가 없습니다" in c.value for c in at.caption)


def test_company_missing_reason_distinguishes_causes(brief: JobBrief) -> None:
    assert company_missing_reason(view_from_brief(brief)) is None  # 회사 특정됨
    base = brief.model_copy(update={"data_availability": {"dart": False}})
    for resolution, expected in (
        ("user_none", "해당 없음"),
        ("not_found", "찾지 못했습니다"),
        ("", "특정하지 못했습니다"),
    ):
        view = view_from_brief(base.model_copy(update={"company_resolution": resolution}))
        assert expected in (company_missing_reason(view) or "")


def test_brief_label_and_gap_expanders(user_dir: Path, brief: JobBrief) -> None:
    (user_dir / "briefs").mkdir()
    (user_dir / "briefs" / f"{brief.id}.json").write_text(brief.model_dump_json(), "utf-8")
    label = state.brief_label(brief.id)
    assert label.startswith("가상전자 · 공정 분석 · ") and brief.id not in label
    assert state.brief_label("없는-브리프") == "없는-브리프"
    at = AppTest.from_file(APP, default_timeout=30)
    at.session_state["brief"] = brief
    at.run()
    assert not at.dataframe or all("요구 역량" not in df.value.columns for df in at.dataframe)
    [fold] = [e for e in at.expander if e.label == "판단 근거와 보완 방법"]
    assert "필수 · 근거 경험: 삭제된 경험" in _texts(fold.markdown)


def _disclosure_section_app() -> None:
    """공시 목록, 빈 목록, 회사 미특정을 차례로 그린다(AppTest용 스크립트)."""
    from datetime import date

    from jobbrief.schemas.news import DisclosureItem, NewsDigest
    from jobbrief.ui.runner import BriefView
    from jobbrief.ui.sections import render_news

    item = DisclosureItem(
        rcept_no="20261201000001", report_nm="유상증자결정", rcept_date=date(2026, 12, 1)
    )
    for items, corp in (([item], "00000001"), ([], "00000001"), ([], None)):
        news = NewsDigest(disclosures=items, requested_days=60)
        render_news(BriefView(news=news, corp_code=corp, done={"news_digest"}))


def test_disclosure_section_lists_date_title_and_dart_link() -> None:
    at = AppTest.from_function(_disclosure_section_app, default_timeout=30).run()

    assert not at.exception
    md = _texts(at.markdown)
    assert 'rcpNo=20261201000001" target="_blank" rel="noopener">유상증자결정</a>' in md
    assert "<span>12.01</span>" in md and "최근 60일" in md
    assert "최근 60일 공시가 없습니다." in md
    assert "회사를 특정하지 못해 공시를 조회하지 않았습니다." in md


def test_view_from_brief_marks_all_sections_done(brief: JobBrief) -> None:
    view = view_from_brief(brief)
    assert all(view.ready(s) for s in runner.SECTION_NODES)
    assert view.data_availability == brief.data_availability
