"""실제 Anthropic API를 1회 호출하는 통합 테스트 (기본 실행에서 제외)."""

import pytest

from jobbrief.config import Settings
from jobbrief.llm.client import AnthropicClient


@pytest.mark.integration
def test_anthropic_real_call() -> None:
    settings = Settings()  # .env에서 키를 읽는다
    if settings.anthropic_api_key is None:
        pytest.skip("ANTHROPIC_API_KEY가 설정되지 않았습니다")
    client = AnthropicClient(settings)
    text = client.complete("한 문장으로만 답하세요.", "안녕이라고 인사해 주세요.", max_tokens=64)
    print(f"\n응답: {text}")
    print(f"토큰 사용량: input={client.usage.input_tokens} output={client.usage.output_tokens}")
    assert text.strip()
    assert client.usage.calls == 1
