import io
import logging

from jobbrief.logging_setup import setup_logging


def test_korean_log_on_cp949_console() -> None:
    buf = io.BytesIO()
    stream = io.TextIOWrapper(buf, encoding="cp949", errors="strict", write_through=True)
    setup_logging("INFO", stream=stream)
    logging.getLogger("t").info("한글 로그 ✓ 😀")
    stream.flush()
    text = buf.getvalue().decode("utf-8")
    assert "한글 로그 ✓ 😀" in text


def test_level_applied() -> None:
    setup_logging("DEBUG", stream=io.StringIO())
    assert logging.getLogger().level == logging.DEBUG
    setup_logging("WARNING", stream=io.StringIO())
    assert logging.getLogger().level == logging.WARNING
