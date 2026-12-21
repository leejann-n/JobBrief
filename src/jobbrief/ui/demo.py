"""읽기 전용 데모 모드의 공용 도우미(`DEMO_MODE`)."""

from __future__ import annotations

from jobbrief.config import get_settings
from jobbrief.ui.notice import notice

DEMO_NOTICE = "데모에서는 저장된 예시만 볼 수 있습니다."


def is_demo() -> bool:
    """데모 모드(저장된 가상 예시만 읽기 전용으로 보여 주는 모드)인지."""
    return get_settings().demo_mode


def demo_notice() -> None:
    """생성·입력이 막혀 있는 자리에 둔다."""
    notice("info", DEMO_NOTICE)
