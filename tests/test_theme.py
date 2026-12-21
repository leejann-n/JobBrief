"""신문 테마: 색 대비(4.5:1), config.toml과 토큰 일치."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from jobbrief.ui import theme

CONFIG = Path(__file__).parents[1] / ".streamlit" / "config.toml"


def _luminance(color: str) -> float:
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a: str, b: str) -> float:
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("text", theme.TEXT_COLORS)
@pytest.mark.parametrize("background", [theme.PAPER, theme.BACKDROP])
def test_text_colors_meet_contrast_on_both_backgrounds(text: str, background: str) -> None:
    assert _contrast(text, background) >= 4.5


def test_streamlit_config_matches_theme_tokens() -> None:
    config = tomllib.loads(CONFIG.read_text("utf-8"))["theme"]

    assert config["base"] == "light"
    assert config["backgroundColor"] == theme.PAPER
    assert config["secondaryBackgroundColor"] == theme.BACKDROP
    assert config["textColor"] == theme.INK
    assert config["primaryColor"] == theme.ACCENT == config["linkColor"]
    assert "Noto Sans KR" in config["font"] and "Noto Serif KR" in config["headingFont"]


def test_inline_code_uses_palette_colors() -> None:
    # 기본값은 초록 글자다
    config = tomllib.loads(CONFIG.read_text("utf-8"))["theme"]

    assert config["codeTextColor"] == theme.INK
    assert config["codeBackgroundColor"] == theme.BOX


def test_streamlit_toolbar_is_minimal() -> None:
    # Deploy 버튼과 ⋮ 메뉴를 감춘다
    config = tomllib.loads(CONFIG.read_text("utf-8"))

    assert config["client"]["toolbarMode"] == "minimal"


def test_body_column_is_limited_on_pages_two_and_three_only() -> None:
    # 2·3면은 보조 단이 옆에 있어 본문 단(jb-main-*)만 720px 안팎으로 묶는다
    assert '[class*="st-key-jb-main-"]' in theme.CSS
    assert "max-width:752px" in theme.CSS  # 본문 720px + 오른쪽 여백 32px
    source = Path(theme.__file__).parent
    # 면 전체를 묶는 컨테이너는 없다(보조 단까지 좁아지지 않게)
    assert "jb-column" not in theme.CSS + (source / "app.py").read_text("utf-8")


def test_pages_two_and_three_use_the_small_masthead() -> None:
    for tab in (2, 3):
        selected = f'[data-testid="stTab"]:nth-of-type({tab})[aria-selected="true"]'
        assert f"{selected}) .jb-box" in theme.CSS


def test_css_overrides_faded_caption_color() -> None:
    # Streamlit 캡션은 글자를 흐리게 해 4.5:1에 못 미친다
    assert "stCaptionContainer" in theme.CSS
    assert theme.MUTED in theme.CSS
