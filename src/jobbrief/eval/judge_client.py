"""평가 전용: 다른 모델 judge 클라이언트(`JUDGE_LLM_MODEL`, CLAUDE.md 예외).

제품 경로(graph·analysis·documents·interview·ui)는 이 모듈을 쓰지 않고 `JUDGE_LLM_MODEL`도 읽지
않는다(`tests/test_phase18_verify.py`가 소스를 검사한다).
"""

from __future__ import annotations

from typing import Any

from jobbrief.config import Settings, get_settings
from jobbrief.llm.client import MODEL_PRICE_MULTIPLIER, AnthropicClient


def make_judge_client(
    settings: Settings | None = None, client: Any | None = None
) -> AnthropicClient:
    """`JUDGE_LLM_MODEL`로 지정한 모델의 judge 클라이언트(추론 강도는 기본 high).

    설정이 비어 있거나 단가를 모르는 모델이면 예외를 낸다(비용 상한을 지킬 수 없으므로).
    """
    settings = settings or get_settings()
    model = settings.judge_llm_model
    if not model:
        raise ValueError("JUDGE_LLM_MODEL이 비어 있습니다(.env에 모델명을 지정하세요)")
    if model not in MODEL_PRICE_MULTIPLIER:
        raise ValueError(
            f"단가를 모르는 모델입니다: {model!r} (가능: {sorted(MODEL_PRICE_MULTIPLIER)})"
        )
    return AnthropicClient(settings, client=client, model=model)
