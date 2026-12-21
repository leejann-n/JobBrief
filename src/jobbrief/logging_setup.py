"""로깅 설정. LOG_LEVEL을 반영하고 콘솔 한글 출력이 깨지지 않게 한다."""

from __future__ import annotations

import logging
import sys
from typing import TextIO

_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_HANDLER_MARK = "_jobbrief_handler"


def _make_utf8_safe(stream: TextIO) -> TextIO:
    """스트림이 reconfigure를 지원하면 UTF-8(errors=replace)로 바꾼다."""
    reconfigure = getattr(stream, "reconfigure", None)
    if callable(reconfigure):
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass
    return stream


def setup_logging(level: str | None = None, stream: TextIO | None = None) -> None:
    """루트 로거를 설정한다. level이 없으면 설정(LOG_LEVEL)을 사용한다."""
    if level is None:
        from jobbrief.config import get_settings

        level = get_settings().log_level

    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_MARK, False):
            root.removeHandler(handler)

    handler = logging.StreamHandler(_make_utf8_safe(stream or sys.stderr))
    handler.setFormatter(logging.Formatter(_FORMAT))
    setattr(handler, _HANDLER_MARK, True)
    root.addHandler(handler)
    root.setLevel(level.upper())
    # httpx는 INFO에서 요청 URL을 찍는데 쿼리스트링에 API 키(crtfc_key 등)가 들어 있다.
    # httpx2는 huggingface_hub 등이 쓰는 로거(요청 URL 로그)다.
    for noisy in ("httpx", "httpx2", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
