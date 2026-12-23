"""저장소에 든 실제 데모 모의 면접 기록: 검사 통과와 '다음 발화 보기' 다시 보기 동작.

외부 API·LLM·네트워크는 쓰지 않는다(`offline` 픽스처가 막는다). 데모 폴더는 읽기만 한다.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.config import get_settings
from jobbrief.demo_data import validate_demo_dir
from jobbrief.schemas.interview import MockRecord
from test_demo_mode import APP, TABS, offline  # noqa: F401  (픽스처)

REPO_DEMO = Path(__file__).parents[1] / "data" / "demo"


def _record_path(root: Path) -> Path:
    paths = sorted((root / "interview").glob("*.mock-*.json"))
    assert len(paths) == 1  # 데모는 한 판만 둔다
    return paths[0]


def test_committed_mock_record_is_a_finished_session_of_the_saved_question_set() -> None:
    record = MockRecord.model_validate_json(_record_path(REPO_DEMO).read_text("utf-8"))
    saved = next((REPO_DEMO / "interview").glob("*.interview.json"))
    interview = json.loads(saved.read_text("utf-8"))
    assert record.finished and record.summary and record.set_id == interview["set_id"]
    assert {q["id"] for q in interview["questions"]} >= set(record.question_ids)
    assert len(record.question_ids) == 5
    assert max(len(t.text) for t in record.turns) <= 2000  # 답변 상한 안
    assert validate_demo_dir(REPO_DEMO) == []


@pytest.fixture
def demo_copy(tmp_path: Path) -> Path:
    root = tmp_path / "demo"
    shutil.copytree(REPO_DEMO, root)
    return root


def _edit(path: Path, change) -> None:  # type: ignore[no-untyped-def]
    data = json.loads(path.read_text("utf-8"))
    change(data)
    path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")


def test_mock_record_with_a_different_question_set_is_reported(demo_copy: Path) -> None:
    _edit(_record_path(demo_copy), lambda d: d.update(set_id="다른세트"))
    assert any("질문 세트와 맞지 않습니다" in p for p in validate_demo_dir(demo_copy))


def test_mock_record_with_an_unknown_question_is_reported(demo_copy: Path) -> None:
    _edit(_record_path(demo_copy), lambda d: d["question_ids"].append("iq-99"))
    assert any("세트에 없는 질문" in p for p in validate_demo_dir(demo_copy))


def test_unfinished_mock_record_is_not_a_valid_demo_example(demo_copy: Path) -> None:
    _edit(_record_path(demo_copy), lambda d: d.update(finished=False))
    assert any("끝나지 않았거나" in p for p in validate_demo_dir(demo_copy))


def test_mock_record_with_risky_text_is_reported(demo_copy: Path) -> None:
    def leak(d: dict) -> None:
        d["turns"][1]["text"] += " 문의 someone@example.com"

    _edit(_record_path(demo_copy), leak)
    assert any("위험 패턴(이메일)" in p for p in validate_demo_dir(demo_copy))


def _bubbles(at: AppTest) -> list[str]:
    return [" ".join(m.value for m in c.markdown) for c in at.chat_message]


def _click(at: AppTest, label: str) -> None:
    next(b for b in at.button if b.label == label).click().run()
    assert not at.exception


def test_demo_app_replays_the_committed_session_without_any_writes_or_calls(
    monkeypatch: pytest.MonkeyPatch,
    offline: None,  # noqa: F811
) -> None:
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("DEMO_DATA_DIR", str(REPO_DEMO))
    get_settings.cache_clear()
    try:
        record = MockRecord.model_validate_json(_record_path(REPO_DEMO).read_text("utf-8"))
        before = sorted(p.name for p in REPO_DEMO.rglob("*") if p.is_file())
        at = AppTest.from_file(APP, default_timeout=60).run()
        assert not at.exception and [t.label for t in at.tabs] == TABS
        at.segmented_control[0].set_value("모의 면접").run()
        assert not at.exception
        assert len(_bubbles(at)) == 1  # 첫 발화(첫 준비 질문)만 보인다
        assert at.chat_input[0].disabled is True
        assert not any(b.label == "모의 면접 시작" for b in at.button)
        for expected in range(2, len(record.turns) + 1):
            _click(at, "다음 발화 보기")
            assert len(_bubbles(at)) == expected
        assert not any(b.label == "다음 발화 보기" for b in at.button)
        assert any("종합 의견" in m.value for m in at.markdown)
        assert record.turns[0].text in _bubbles(at)[0]
        _click(at, "처음부터 다시 보기")
        assert len(_bubbles(at)) == 1  # 다시 보기: 처음으로 돌아간다
        assert sorted(p.name for p in REPO_DEMO.rglob("*") if p.is_file()) == before  # 쓰기 없음
    finally:
        get_settings.cache_clear()
