from pathlib import Path

from jobbrief.config import Settings, ensure_dirs


def test_defaults_and_paths(settings: Settings) -> None:
    assert settings.llm_model
    assert isinstance(settings.db_path, Path)
    assert settings.news_lookback_days == 90


def test_ensure_dirs_creates(settings: Settings) -> None:
    ensure_dirs(settings)
    for p in (settings.raw_dir, settings.processed_dir, settings.user_dir, settings.eval_dir):
        assert p.is_dir()
    assert settings.chroma_dir.is_dir()


def test_env_file_utf8(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("NAVER_CLIENT_ID=한글아이디\n", encoding="utf-8")
    s = Settings(_env_file=env)
    assert s.naver_client_id == "한글아이디"
