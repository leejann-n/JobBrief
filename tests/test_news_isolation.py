"""네이버 검색결과가 AI 파이프라인에 들어갈 수 없음을 확인한다. 실제 API·LLM 호출 없음.

새로 만드는 쪽은 구조(import 경계)로, 예전에 저장된 파일의 뉴스 파생분은 읽을 때 제거로 막는다.
"""

from __future__ import annotations

import ast
import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

from jobbrief.analysis.news_policy import strip_news, strip_news_questions
from jobbrief.config import Settings, get_settings
from jobbrief.documents.context import build_brief_summary
from jobbrief.interview.questions import generate_questions
from jobbrief.interview.review import review_answer
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.brief import KeyPoint, KeyPoints
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.interview import InterviewQuestion, InterviewRelated, InterviewResult
from jobbrief.schemas.news import DisclosureItem, NewsDigest, NewsTopic
from jobbrief.ui.state import load_interview, read_brief
from test_interview import EXPS, REPORT, _brief, _raw, _review_payload
from test_interview import _llm as _answer_llm

MARK = "뉴스표식"  # 이 문자열이 프롬프트에 보이면 뉴스가 LLM에 들어간 것이다
NEWS_CIT = Citation(source_type="news", title=f"{MARK} 기사 제목", ref="https://media.test/a")
DISC_CIT = Citation(source_type="disclosure", title="유상증자결정", ref="20261201000001")
ROOT = Path(__file__).resolve().parents[1]
CLIENT_MODULE = "jobbrief.data.news"
ALLOWED_IMPORTERS = {"src/jobbrief/ui/tab_news.py", "src/jobbrief/data/news/client.py"}


def _sources() -> list[Path]:
    return [*(ROOT / "src" / "jobbrief").rglob("*.py"), *(ROOT / "scripts").glob("*.py")]


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{a.name}" for a in node.names)
    return names


def test_only_the_news_tab_can_reach_naver_results() -> None:
    importers, readers = set(), set()
    for path in _sources():
        relative = path.relative_to(ROOT).as_posix()
        if any(n.startswith(CLIENT_MODULE) for n in _imports(path)):
            importers.add(relative)
        source = path.read_text(encoding="utf-8")
        if "NewsItem" in source or "news_search" in source:
            readers.add(relative)

    assert importers <= ALLOWED_IMPORTERS and "src/jobbrief/ui/tab_news.py" in importers
    assert readers <= ALLOWED_IMPORTERS | {"src/jobbrief/schemas/news.py"}


def test_there_is_no_setting_that_turns_news_into_llm_input() -> None:
    assert "news_llm_enabled" not in Settings.model_fields


def _old_brief():
    """뉴스를 쓰던 때 저장한 형태의 브리프: 뉴스 주제 + 공시 전용 주제."""
    return _brief().model_copy(
        update={
            "news": NewsDigest(
                requested_days=30,
                topics=[
                    NewsTopic(
                        category="business",
                        headline=f"{MARK} 투자",
                        summary=f"{MARK} 요약",
                        citations=[NEWS_CIT, DISC_CIT],
                    ),
                    NewsTopic(
                        category="finance",
                        headline="증자 결정",
                        summary="공시 요약",
                        citations=[DISC_CIT],
                    ),
                ],
            ),
            "key_points": KeyPoints(
                company=KeyPoint(text="개요", basis=["company"]),
                fit=KeyPoint(text="증자", basis=["news:2"]),
                recent_issue=KeyPoint(text=f"{MARK} 이슈", basis=["news:1"]),
            ),
        }
    )


def _question(qid: str, text: str, citations: list[Citation]) -> InterviewQuestion:
    return InterviewQuestion(
        id=qid,
        category="company_issue",
        question=text,
        related=InterviewRelated(citations=citations),
    )


def _prompts(llm: FakeLLMClient) -> str:
    return "\n".join(system + "\n" + user for system, user in llm.calls)


def test_strip_news_drops_news_topics_and_remaps_key_points() -> None:
    out = strip_news(_old_brief())

    assert [t.headline for t in out.news.topics] == ["증자 결정"]
    assert out.key_points.recent_issue is None
    assert out.key_points.fit.basis == ["news:1"]
    assert out.key_points.company.basis == ["company"]
    assert MARK not in out.model_dump_json()


def test_strip_news_keeps_disclosures_and_untouched_briefs() -> None:
    brief = _brief()
    assert strip_news(brief) is brief

    item = DisclosureItem(rcept_no="1", report_nm="유상증자결정", rcept_date=date(2026, 12, 1))
    mixed = _old_brief()
    mixed = mixed.model_copy(update={"news": mixed.news.model_copy(update={"disclosures": [item]})})
    assert strip_news(mixed).news.disclosures == [item]


def test_saved_brief_loads_without_news_everywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    briefs = tmp_path / "user" / "briefs"
    briefs.mkdir(parents=True)
    (briefs / "b1.json").write_text(_old_brief().model_dump_json(), "utf-8")

    loaded = [read_brief("b1")]
    for name in ("documents", "interview"):
        path = ROOT / "scripts" / f"{name}.py"
        spec = importlib.util.spec_from_file_location(f"{name}_cli", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        loaded.append(module._load_brief("b1", briefs))
    get_settings.cache_clear()

    assert all(MARK not in b.model_dump_json() for b in loaded)


def test_prompts_from_an_old_brief_have_no_news() -> None:
    llm = FakeLLMClient(
        [json.dumps({"questions": [_raw("company_issue", "증자 배경은?", [REPORT.ref])]})] * 3
    )
    brief = strip_news(_old_brief())

    generate_questions(brief, EXPS, llm=llm)

    assert llm.calls
    assert MARK not in _prompts(llm)
    assert MARK not in build_brief_summary(brief)[0]


def test_saved_news_questions_are_dropped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    result = InterviewResult(
        brief_id="b1",
        questions=[
            _question("iq-01", f"{MARK} 어떻게 보나요?", [NEWS_CIT]),
            _question("iq-02", "증자 배경은?", [DISC_CIT]),
        ],
    )
    folder = tmp_path / "user" / "interview"
    folder.mkdir(parents=True)
    (folder / "b1.interview.json").write_text(result.model_dump_json(), "utf-8")

    loaded = load_interview("b1")
    get_settings.cache_clear()

    assert [q.id for q in loaded.questions] == ["iq-02"]
    assert loaded.notes and MARK not in loaded.model_dump_json()
    assert strip_news_questions(result).questions == loaded.questions


def test_answer_review_prompt_omits_news_citation_titles() -> None:
    llm = _answer_llm(_review_payload())

    review_answer(
        _question("iq-01", "증자 배경은?", [NEWS_CIT, DISC_CIT]),
        "자금 조달을 위한 것으로 이해합니다.",
        strip_news(_old_brief()),
        EXPS,
        llm=llm,
    )

    assert MARK not in _prompts(llm)
    assert DISC_CIT.title in _prompts(llm)
