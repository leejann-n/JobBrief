"""Streamlit Community Cloud 진입 파일(`streamlit_app.py`): 설정 없이 읽기 전용 데모로 뜬다.

외부 API·LLM은 쓰지 않는다. 실제 `data/demo/`를 오프라인 상태로 렌더한다.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from jobbrief.config import get_settings
from test_demo_mode import offline  # noqa: F401  (픽스처)

ROOT = Path(__file__).parents[1]
ENTRY = str(ROOT / "streamlit_app.py")


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch):
    """진입 파일이 환경변수를 바꿔도 다른 테스트로 새지 않게 하고, 설정 캐시를 비운다."""
    monkeypatch.setenv("DEMO_MODE", "false")  # 진입 파일이 이 값을 덮어써야 한다(끝나면 원래대로)
    monkeypatch.delenv("DEMO_DATA_DIR", raising=False)
    # 패키지를 설치하지 않은 배포 환경처럼 `src`를 빼 둔다(끝나면 원래 경로로 되돌아간다)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if Path(p).resolve() != ROOT / "src"])
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_entry_file_starts_the_read_only_demo_without_any_configuration(
    clean_env: None,
    offline: None,  # noqa: F811
) -> None:
    at = AppTest.from_file(ENTRY, default_timeout=60).run()
    assert not at.exception
    assert get_settings().demo_mode is True  # DEMO_MODE=false였어도 진입 파일이 고정한다
    assert [t.label for t in at.tabs] == [
        "1면 · 분석",
        "2면 · 서류 준비",
        "3면 · 면접 준비",
        "4면 · 내 경험",
    ]
    md = "\n".join(str(m.value) for m in at.markdown)
    assert "데모 모드 · 가상 공고 · 예시 화면" in md
    assert "삼성전자 · 반도체 공정 데이터 분석 (신입)" in md


def test_entry_file_makes_the_package_importable_from_the_repository_root(
    clean_env: None,
    offline: None,  # noqa: F811
) -> None:
    """패키지가 설치되지 않은 배포 환경(작업 디렉터리는 저장소 루트)에서도 import되게 한다."""
    AppTest.from_file(ENTRY, default_timeout=60).run()
    assert str(ROOT / "src") in sys.path
