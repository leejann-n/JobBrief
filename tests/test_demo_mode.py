"""읽기 전용 데모 모드: 네트워크 차단 렌더, 클라이언트 미생성, 생성 버튼 비활성화, 쓰기 금지.

외부 API·LLM은 쓰지 않는다. 데모 데이터는 가짜 브리프·서류·면접 결과로 임시 폴더에 만든다.
"""

from __future__ import annotations

import hashlib
import socket
import sys
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.analysis.experience import ExperienceStore
from jobbrief.config import Settings, get_settings
from jobbrief.data.dart.client import DartClient
from jobbrief.data.news.client import NaverNewsClient
from jobbrief.llm.client import AnthropicClient
from jobbrief.schemas.documents import DocumentsResult, QuestionInterpretation
from jobbrief.ui import state
from jobbrief.ui.demo import DEMO_NOTICE
from jobbrief.ui.masthead import DEMO_MODE_TEXT
from test_ui_page3 import EXPS, page3_brief, page3_result

APP = str(Path(__file__).parents[1] / "src" / "jobbrief" / "ui" / "app.py")
LOCAL = {"127.0.0.1", "::1", "localhost"}
TABS = ["1면 · 분석", "2면 · 서류 준비", "3면 · 면접 준비", "4면 · 내 경험"]


class _Boom:
    """접근하면 실패하는 가짜 모듈."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"데모 모드에서 로컬 임베딩({name})에 접근했습니다")


@pytest.fixture
def demo_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """가짜 예시(브리프 b1, 서류, 면접, 경험)가 든 데모 데이터 폴더. 데모 모드를 켠다."""
    root = tmp_path / "demo"
    for sub in ("briefs", "documents", "interview"):
        (root / sub).mkdir(parents=True)
    brief = page3_brief()
    (root / "briefs" / f"{brief.id}.json").write_text(brief.model_dump_json(), "utf-8")
    docs = DocumentsResult(
        brief_id=brief.id,
        interpretations=[QuestionInterpretation(question_id="q2", intent="저장된-의도-문구")],
    )
    (root / "documents" / f"{brief.id}.documents.json").write_text(docs.model_dump_json(), "utf-8")
    result = page3_result("s1")
    (root / "interview" / f"{brief.id}.interview.json").write_text(
        result.model_dump_json(), "utf-8"
    )
    ExperienceStore(root / "experiences.json").save(EXPS)
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("DEMO_DATA_DIR", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """바깥으로 나가는 연결을 막고, 외부 클라이언트·로컬 임베딩 생성을 실패시킨다."""
    real_connect = socket.socket.connect
    real_getaddrinfo = socket.getaddrinfo

    def connect(self: socket.socket, address: Any) -> Any:
        host = address[0] if isinstance(address, tuple) else address
        if host not in LOCAL:
            raise AssertionError(f"데모 모드에서 네트워크에 연결했습니다: {address!r}")
        return real_connect(self, address)

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host not in LOCAL:
            raise AssertionError(f"데모 모드에서 이름 조회를 했습니다: {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    def boom(*_a: Any, **_k: Any) -> None:
        raise AssertionError("데모 모드에서 외부 클라이언트를 만들었습니다")

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", boom)
    for cls in (AnthropicClient, DartClient, NaverNewsClient):
        monkeypatch.setattr(cls, "__init__", boom)
    monkeypatch.setattr(state, "default_deps", boom)
    monkeypatch.setattr(state, "make_brief_client", boom)
    monkeypatch.setitem(sys.modules, "sentence_transformers", _Boom())


def _texts(elements: Any) -> str:
    return "\n".join(str(getattr(e, "value", "")) for e in elements)


def _tree_hash(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    } | {f"{p.relative_to(root)}/": "" for p in sorted(root.rglob("*")) if p.is_dir()}


def _run(keys: bool = False, monkeypatch: pytest.MonkeyPatch | None = None) -> AppTest:
    if keys and monkeypatch:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-anthropic")
        monkeypatch.setenv("DART_API_KEY", "fake-dart")
        monkeypatch.setenv("NAVER_CLIENT_ID", "fake-id")
        monkeypatch.setenv("NAVER_CLIENT_SECRET", "fake-secret")
        get_settings.cache_clear()
    return AppTest.from_file(APP, default_timeout=30).run()


def test_demo_mode_is_off_by_default() -> None:
    assert Settings(_env_file=None).demo_mode is False


def test_demo_data_dir_defaults_to_the_repo_not_the_working_directory() -> None:
    expected = Path(__file__).parents[1] / "data" / "demo"
    assert Settings(_env_file=None).demo_data_dir == expected


def test_demo_renders_offline_with_the_saved_example(demo_dir: Path, offline: None) -> None:
    at = _run()
    assert not at.exception
    assert [t.label for t in at.tabs] == TABS  # 뉴스 검색 탭 없음
    md = _texts(at.markdown)
    assert md.count(DEMO_MODE_TEXT) == 1  # 상단 고정 표시
    assert "THE JOBBRIEF" in md and "가상전자 · 공정 분석" in md  # 첫 예시를 자동으로 보여 줌
    assert "저장된-의도-문구" in md  # 2면: 저장된 서류 준비 결과
    assert "수율 지표는?" in md  # 3면: 저장된 예상 질문
    assert "API 키 상태" not in _texts(at.sidebar.subheader)
    assert "네이버" not in _texts(at.sidebar.markdown) + _texts(at.sidebar.caption)


def test_demo_never_creates_clients_even_when_keys_exist(
    demo_dir: Path, offline: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = _run(keys=True, monkeypatch=monkeypatch)
    assert not at.exception  # 클라이언트를 만들면 offline 픽스처가 예외를 낸다
    with pytest.raises(state.DemoReadOnlyError):
        state.get_llm()
    with pytest.raises(state.DemoReadOnlyError):
        state.get_base_deps()


def test_demo_disables_every_generation_control(demo_dir: Path, offline: None) -> None:
    at = _run()
    labels = {b.label: b.proto.disabled for b in at.button}
    for label in ("브리프 만들기", "서류 준비 다시 만들기", "첨삭 받기", "예상 질문 다시 만들기"):
        assert labels.get(label) is True, f"{label} 버튼이 비활성화되지 않았습니다"
    assert all(t.proto.disabled for t in at.text_area), "입력칸이 남아 있습니다"
    assert _texts(at.markdown).count(DEMO_NOTICE) >= 3  # 1·2·3면 안내
    at.button(key="pick_iq-01").click().run()  # 질문을 골라도 피드백 입력은 막혀 있다
    assert not at.exception
    assert {b.label: b.proto.disabled for b in at.button}["피드백 받기"] is True


def test_demo_experience_tab_is_a_read_only_table(demo_dir: Path, offline: None) -> None:
    at = _run()
    tab = at.tabs[3]
    assert len(tab.dataframe) == 1 and not tab.get("data_editor")
    assert all(b.label != "저장" for b in tab.button)
    assert "이력서 업로드" not in _texts(tab.markdown) + _texts(tab.subheader)
    assert not tab.get("file_uploader")


def test_demo_never_writes(demo_dir: Path, offline: None) -> None:
    before = _tree_hash(demo_dir)
    at = _run()
    at.button(key="pick_iq-01").click().run()
    assert not at.exception
    assert _tree_hash(demo_dir) == before
    brief = page3_brief()
    with pytest.raises(state.DemoReadOnlyError):
        state.save_documents(DocumentsResult(brief_id=brief.id), [], [], brief)
    with pytest.raises(state.DemoReadOnlyError):
        state.save_interview(page3_result("s2"), [])
    assert _tree_hash(demo_dir) == before
