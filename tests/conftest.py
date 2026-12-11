"""공통 픽스처."""

from __future__ import annotations

from pathlib import Path

import pytest

from jobbrief.config import Settings, get_settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """임시 디렉터리 기반 Settings (.env 무시)."""
    get_settings.cache_clear()
    yield Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "processed" / "jobbrief.db",
        chroma_dir=tmp_path / "data" / "processed" / "chroma",
    )
    get_settings.cache_clear()
