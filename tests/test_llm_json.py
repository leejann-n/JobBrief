import pytest
from pydantic import BaseModel

from jobbrief.llm.client import AnthropicClient, LLMOutputError, extract_json
from jobbrief.llm.fake import FakeLLMClient


class Out(BaseModel):
    name: str
    score: int


def test_valid_first_try() -> None:
    fake = FakeLLMClient(['{"name": "가나", "score": 3}'])
    assert fake.complete_json("s", "u", Out) == Out(name="가나", score=3)
    assert len(fake.calls) == 1


def test_code_block_and_noise() -> None:
    assert extract_json('설명\n```json\n{"a": 1}\n```\n끝') == {"a": 1}
    assert extract_json('결과는 {"a": 2} 입니다') == {"a": 2}


def test_retry_then_success_includes_error() -> None:
    fake = FakeLLMClient(["이건 JSON이 아님", '{"name": "x", "score": 1}'])
    assert fake.complete_json("s", "u", Out).score == 1
    assert len(fake.calls) == 2
    assert "이전 응답의 오류" in fake.calls[1][1]


def test_schema_violation_retry() -> None:
    fake = FakeLLMClient(['{"name": "x"}', '{"name": "x", "score": 2}'])
    assert fake.complete_json("s", "u", Out).score == 2


def test_retry_failure_raises() -> None:
    fake = FakeLLMClient(["bad", "still bad"])
    with pytest.raises(LLMOutputError):
        fake.complete_json("s", "u", Out)
    assert len(fake.calls) == 2


def test_fake_dict_keys() -> None:
    fake = FakeLLMClient({"공고": "A", "이력서": "B"})
    assert fake.complete("s", "이력서 분석") == "B"


class _Resp:
    class usage:  # noqa: N801
        input_tokens = 10
        output_tokens = 5

    class _Block:
        type = "text"
        text = "안녕"

    content = [_Block()]


class _Messages:
    def __init__(self) -> None:
        self.kwargs: dict = {}

    def create(self, **kw):
        self.kwargs = kw
        return _Resp()


class _SDK:
    def __init__(self) -> None:
        self.messages = _Messages()


def test_anthropic_client_guardrails_and_usage(settings) -> None:
    sdk = _SDK()
    c = AnthropicClient(settings, client=sdk)
    assert c.complete("나의 시스템", "u") == "안녕"
    sent = sdk.messages.kwargs
    assert sent["model"] == settings.llm_model
    assert sent["system"].endswith("나의 시스템")
    assert len(sent["system"]) > len("나의 시스템")
    assert (c.usage.calls, c.usage.input_tokens, c.usage.output_tokens) == (1, 10, 5)
