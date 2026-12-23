"""모의 면접 기록 파일 저장·읽기(CLI·UI 공용). 한 판 = 파일 하나, 턴마다 같은 파일에 다시 쓴다.

파일 이름: `{브리프 ID}.mock-{시작 시각}.json`. 개인정보(지원자 답변)가 들어 있어 `data/user/`에
두고 git에는 올리지 않는다. 데모는 가상 답변으로 만든 파일을 `data/demo/interview/`에 둔다.
"""

from __future__ import annotations

import logging
from pathlib import Path

from jobbrief.schemas.interview import MockRecord

logger = logging.getLogger(__name__)
STAMP_FORMAT = "%Y%m%d-%H%M%S"


def record_path(folder: Path, record: MockRecord) -> Path:
    """기록 파일 경로. 시작 시각이 같은 판은 같은 파일이다(턴마다 덮어쓴다)."""
    return folder / f"{record.brief_id}.mock-{record.created_at.strftime(STAMP_FORMAT)}.json"


def save_record(folder: Path, record: MockRecord) -> Path:
    """기록을 저장한다(폴더가 없으면 만든다)."""
    folder.mkdir(parents=True, exist_ok=True)
    path = record_path(folder, record)
    path.write_text(record.model_dump_json(indent=2), encoding="utf-8")
    return path


def latest_record(folder: Path, brief_id: str) -> MockRecord | None:
    """이 브리프의 가장 최근 기록(없거나 읽을 수 없으면 None). 읽기만 하고 폴더를 만들지 않는다."""
    for path in sorted(folder.glob(f"{brief_id}.mock-*.json"), reverse=True):
        try:
            return MockRecord.model_validate_json(path.read_text(encoding="utf-8-sig"))
        except Exception:
            logger.exception("모의 면접 기록 읽기 실패: %s", path.name)
    return None
