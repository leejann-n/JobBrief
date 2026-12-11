"""SQLite 연결. 쓰기용 `connect()`와 읽기 전용 `connect_readonly()`를 분리한다."""

from __future__ import annotations

import sqlite3
from pathlib import Path

_SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def _resolve(db_path: Path | str | None) -> Path:
    if db_path is not None:
        return Path(db_path)
    from jobbrief.config import get_settings

    return get_settings().db_path


def connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    """쓰기 가능한 연결을 열고 스키마(CREATE IF NOT EXISTS)를 보장한다."""
    path = _resolve(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA_PATH.read_text(encoding="utf-8"))
    return conn


def connect_readonly(db_path: Path | str | None = None) -> sqlite3.Connection:
    """읽기 전용(`mode=ro`) 연결. SQL 도구(Phase 4 이후)는 이 함수만 쓴다."""
    path = _resolve(db_path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"DB 파일이 없습니다: {path}")
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn
