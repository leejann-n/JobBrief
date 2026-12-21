"""데모 데이터 검사: 인용 길이(200자 이하), 위험 패턴(경로·키·이메일·네이버), 스키마, 고아 파일.

외부 호출 없음. 저장소에 든 실제 `data/demo/`도 같은 검사를 통과해야 한다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from jobbrief.config import get_settings
from jobbrief.demo_data import (
    find_snippets,
    scan_risks,
    trim_snippet,
    trim_snippets,
    validate_demo_dir,
)
from jobbrief.schemas.brief import JobBrief
from test_demo_mode import APP, demo_dir, offline  # noqa: F401  (픽스처)

REPO_DEMO = Path(__file__).parents[1] / "data" / "demo"


def _edit(path: Path, change: Any) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _brief_path(root: Path) -> Path:
    return next((root / "briefs").glob("*.json"))


def test_trim_snippet_cuts_on_a_word_boundary_and_keeps_short_text() -> None:
    assert trim_snippet("짧은 문장", 200) == "짧은 문장"
    text = ("가나다 " * 100).strip()  # 공백으로 끊기는 긴 글
    out = trim_snippet(text, 200)
    assert len(out) <= 200 and text.startswith(out) and not out.endswith(" ")
    assert len(trim_snippet("가" * 500, 200)) == 200  # 공백이 없으면 글자 수로 자른다


def test_trim_snippets_edits_nested_data_in_place_and_counts() -> None:
    data = {"a": [{"snippet": "가" * 250}, {"snippet": "나"}], "b": {"snippet": None}}
    assert trim_snippets(data) == 1
    assert [len(s) for s in find_snippets(data)] == [200, 1]


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (r"저장 위치 C:\Users\someone\data", "경로"),
        ("/Users/someone/work", "경로"),
        ("키 sk-ant-api03-abcdefghijklmnop", "키"),
        ("ANTHROPIC_API_KEY=abcdefghijklmnop", "키"),
        ("문의 someone@example.com", "이메일"),
        ("연락처 010-1234-5678", "전화번호"),
        ("네이버 뉴스에서", "네이버"),
        ("see openapi.naver.com", "네이버"),
    ],
)
def test_scan_risks_names_each_kind(text: str, kind: str) -> None:
    assert kind in scan_risks(text)


def test_scan_risks_passes_normal_text_and_checks_extra_names() -> None:
    assert (
        scan_risks("삼성전자는 사업보고서를 2026-03-10에 공시했습니다. 접수번호 20260310002820")
        == []
    )
    assert scan_risks("작성자 홍길동", extra_names=["홍길동"]) == ["이름:홍길동"]


def test_valid_demo_dir_has_no_problems(demo_dir: Path) -> None:  # noqa: F811
    assert validate_demo_dir(demo_dir) == []


def test_long_snippet_is_reported(demo_dir: Path) -> None:  # noqa: F811
    def change(d: dict) -> None:
        d["risks"][0]["citations"][0]["snippet"] = "가" * 250

    _edit(_brief_path(demo_dir), change)
    assert any("200자" in p for p in validate_demo_dir(demo_dir))


def test_news_citation_is_reported(demo_dir: Path) -> None:  # noqa: F811
    def change(d: dict) -> None:
        d["risks"][0]["citations"][0]["source_type"] = "news"

    _edit(_brief_path(demo_dir), change)
    assert any("news" in p for p in validate_demo_dir(demo_dir))


def test_risky_text_anywhere_is_reported(demo_dir: Path) -> None:  # noqa: F811
    def change(d: dict) -> None:
        d["company"]["summary"] = r"저장 위치 C:\Users\someone"

    _edit(_brief_path(demo_dir), change)
    assert any("경로" in p for p in validate_demo_dir(demo_dir))


def test_broken_schema_is_reported(demo_dir: Path) -> None:  # noqa: F811
    _brief_path(demo_dir).write_text('{"id": "b1"}', encoding="utf-8")
    assert any("스키마" in p for p in validate_demo_dir(demo_dir))


def test_files_of_an_unknown_brief_are_reported(demo_dir: Path) -> None:  # noqa: F811
    src = next((demo_dir / "interview").glob("*.interview.json"))
    (demo_dir / "interview" / "없는-브리프.interview.json").write_text(
        src.read_text(encoding="utf-8"), encoding="utf-8"
    )
    assert any("없는-브리프" in p for p in validate_demo_dir(demo_dir))


def test_demo_dir_without_briefs_is_reported(tmp_path: Path) -> None:
    (tmp_path / "briefs").mkdir()
    assert any("브리프가 없습니다" in p for p in validate_demo_dir(tmp_path))


def test_committed_demo_data_passes_every_check() -> None:
    assert validate_demo_dir(REPO_DEMO) == []


def test_committed_demo_renders_offline_with_the_real_generation_date(
    monkeypatch: pytest.MonkeyPatch,
    offline: None,  # noqa: F811
) -> None:
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.delenv("DEMO_DATA_DIR", raising=False)
    get_settings.cache_clear()
    try:
        at = AppTest.from_file(APP, default_timeout=60).run()
        assert not at.exception
        md = "\n".join(str(m.value) for m in at.markdown)
        assert "삼성전자 · 반도체 공정 데이터 분석 (신입)" in md  # 첫 화면은 posting_a
        assert "2026년 12월 21일 월요일" in md  # 파일명 끝은 20261221, 화면의 날짜는 생성일
        assert "20261211" not in md  # 옛 날짜가 화면에 나오지 않는다
        assert "데모 모드 · 가상 공고 · 예시 화면" in md
        assert "공정 불량 예측 프로젝트" in md  # 3면: 저장된 예상 질문
    finally:
        get_settings.cache_clear()


def test_committed_demo_opens_on_the_samsung_posting_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jobbrief.ui import state

    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.delenv("DEMO_DATA_DIR", raising=False)
    get_settings.cache_clear()
    try:
        assert get_settings().demo_data_dir == REPO_DEMO
        ids = state.list_briefs()
        assert len(ids) == 2
        first = JobBrief.model_validate_json(
            (REPO_DEMO / "briefs" / f"{ids[0]}.json").read_text(encoding="utf-8")
        )
        assert first.posting.company_name == "삼성전자"
        assert first.created_at.date().isoformat() == "2026-12-21"  # 실제 생성일
    finally:
        get_settings.cache_clear()
