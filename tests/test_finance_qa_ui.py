"""1면 "숫자로 물어보기": 표·문장 HTML, 데모 모드(입력 막힘·저장된 예시만·네트워크 없음), 라이브 경로.

외부 API·LLM은 쓰지 않는다(가짜 LLM, 임시 DB).
"""

# ruff: noqa: F811, E501  (가져온 픽스처를 인자로 다시 받는다)

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.config import get_settings
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.finance_qa import AnswerColumn, FinanceAnswer, FinanceQaDemo
from jobbrief.ui import finance_qa as ui
from jobbrief.ui.demo import DEMO_NOTICE
from test_demo_mode import APP, _texts, _tree_hash, demo_dir, offline  # noqa: F401  (픽스처)
from test_safe_sql import source  # noqa: F401  (픽스처)

REPO_DEMO = Path(__file__).parents[1] / "data" / "demo"


def _answer(**kw: object) -> FinanceAnswer:
    base = {
        "question": "가나전자 영업이익은?",
        "status": "answered",
        "columns": [
            AnswerColumn(name="corp_name", label="회사", kind="text"),
            AnswerColumn(name="operating_income", label="영업이익", kind="amount"),
        ],
        "display_rows": [["가나전자", "180원"]],
        "sentence": "가나전자 · 영업이익 180원",
        "sql": "SELECT 1",
        "source_note": "출처: DART",
    }
    return FinanceAnswer(**{**base, **kw})


def test_table_and_sentence_html_escape_their_values() -> None:
    answer = _answer(
        columns=[AnswerColumn(name="corp_name", label="<b>회사</b>", kind="text")],
        display_rows=[["<script>x</script>"]],
        sentence="a<b\nc",
    )
    table = ui.answer_table_html(answer)
    assert "<script>" not in table and "&lt;script&gt;" in table and "&lt;b&gt;회사" in table
    assert ui.sentence_html(answer.sentence) == '<p class="jb-fq-sentence">a&lt;b<br>c</p>'
    assert ui.answer_table_html(_answer(display_rows=[])) == ""


def test_demo_finance_qa_in_the_committed_file_loads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEMO_DATA_DIR", str(REPO_DEMO))
    get_settings.cache_clear()
    try:
        demo = ui.load_demo_examples()
    finally:
        get_settings.cache_clear()
    assert isinstance(demo, FinanceQaDemo) and len(demo.examples) >= 5


def _with_examples(root: Path) -> None:
    (root / "finance_qa.json").write_text(
        (REPO_DEMO / "finance_qa.json").read_text(encoding="utf-8"), encoding="utf-8"
    )


def _buttons(at: AppTest) -> dict[str, object]:
    return {b.key: b for b in at.button if b.key and b.key.startswith("jb_fq_ex_")}


def test_demo_disables_the_input_and_shows_only_saved_examples(
    demo_dir: Path, offline: None
) -> None:
    _with_examples(demo_dir)
    before = _tree_hash(demo_dir)
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    md = _texts(at.markdown)
    assert "숫자로 물어보기" in md
    field = next(t for t in at.text_input if t.key == "jb_fq_demo_input")
    assert field.disabled
    assert DEMO_NOTICE in md
    assert not [b for b in at.button if b.label == "물어보기"]  # 라이브 제출 버튼 없음
    buttons = _buttons(at)
    assert len(buttons) >= 5
    buttons["jb_fq_ex_q1"].click().run()  # 첫 예시
    assert not at.exception
    md = _texts(at.markdown)
    assert "삼성전자 · 2025: 영업이익" in md and "OpenDART" in md
    assert any("실행한 SQL" in e.label for e in at.expander)
    assert _tree_hash(demo_dir) == before  # 아무것도 쓰지 않았다


def test_demo_refusal_example_shows_the_reason_without_numbers_or_sql(
    demo_dir: Path, offline: None
) -> None:
    _with_examples(demo_dir)
    at = AppTest.from_file(APP, default_timeout=30).run()
    refusal_id = next(
        e["id"]
        for e in json.loads((demo_dir / "finance_qa.json").read_text("utf-8"))["examples"]
        if e["answer"]["status"] == "refused"
    )
    _buttons(at)[f"jb_fq_ex_{refusal_id}"].click().run()
    md = _texts(at.markdown)
    assert "적재되지 않은 연도입니다" in md
    assert not any("실행한 SQL" in e.label for e in at.expander)


def test_demo_without_the_file_says_so_instead_of_failing(demo_dir: Path, offline: None) -> None:
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert "저장된 질의 예시를 불러오지 못했습니다" in _texts(at.markdown)


def test_live_ask_runs_the_whole_pipeline_on_a_sandbox_copy(
    source: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = json.dumps(
        {
            "answerable": True,
            "reason_code": None,
            "sql": "SELECT c.corp_name, k.year, k.operating_income FROM key_metrics k "
            "JOIN companies c ON c.corp_code = k.corp_code WHERE k.corp_code = '00000001' AND k.year = 2025",
            "columns": [],
            "calcs": [],
        }
    )
    llm = FakeLLMClient([plan])
    monkeypatch.setattr(ui, "connect_readonly", lambda: source)
    monkeypatch.setattr(ui, "get_llm", lambda: llm)
    answer = ui._ask("가나전자 작년 영업이익은?", None)
    assert answer.status == "answered" and answer.rows[0][1:] == [2025, 180]
    assert len(llm.calls) == 1
    with pytest.raises(sqlite3.ProgrammingError):  # 원본 연결은 질의 뒤 닫혔다
        source.execute("SELECT 1")
