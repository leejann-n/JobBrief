"""재시도 사유 기록: 로그와 `retry_events`에 오류·응답 길이·stop_reason이 남는다(가짜 SDK)."""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel

from jobbrief.config import Settings
from jobbrief.llm.client import AnthropicClient
from jobbrief.llm.fake import FakeLLMClient


class Out(BaseModel):
    name: str
    score: int


class _Block:
    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text


class _Usage:
    input_tokens = 10
    output_tokens = 7


class _Resp:
    usage = _Usage()

    def __init__(self, text: str, stop_reason: str) -> None:
        self.content = [_Block(text)]
        self.stop_reason = stop_reason


class _Messages:
    def __init__(self, responses: list[_Resp]) -> None:
        self._responses = responses

    def create(self, **kw: Any) -> _Resp:
        return self._responses.pop(0)


class _SDK:
    def __init__(self, responses: list[_Resp]) -> None:
        self.messages = _Messages(responses)


def test_truncated_first_response_is_recorded_with_stop_reason(settings: Settings, caplog) -> None:
    truncated = '{"name": "가나", "sc'
    sdk = _SDK([_Resp(truncated, "max_tokens"), _Resp('{"name": "가나", "score": 3}', "end_turn")])
    client = AnthropicClient(settings, client=sdk)
    with caplog.at_level(logging.WARNING):
        assert client.complete_json("s", "u", Out, max_tokens=50).score == 3
    assert len(client.retry_events) == 1
    event = client.retry_events[0]
    assert event["stop_reason"] == "max_tokens" and event["output_tokens"] == 7
    assert event["max_tokens"] == 50 and event["schema"] == "Out"
    assert event["response_chars"] == len(truncated) and event["response_tail"] == truncated
    assert event["error_type"] and event["error"]
    assert "stop_reason=max_tokens" in caplog.text and f"응답 {len(truncated)}자" in caplog.text


def test_schema_violation_is_recorded_on_fake_client() -> None:
    fake = FakeLLMClient(['{"name": "x"}', '{"name": "x", "score": 2}'])
    assert fake.complete_json("s", "u", Out).score == 2
    assert [e["error_type"] for e in fake.retry_events] == ["ValidationError"]
    assert "score" in fake.retry_events[0]["error"]
    assert fake.retry_events[0]["response_head"] == '{"name": "x"}'


def test_no_event_when_first_response_is_valid() -> None:
    fake = FakeLLMClient(['{"name": "x", "score": 1}'])
    fake.complete_json("s", "u", Out)
    assert fake.retry_events == []


def test_long_response_is_clipped_in_event() -> None:
    fake = FakeLLMClient(["가" * 5000, '{"name": "x", "score": 1}'])
    fake.complete_json("s", "u", Out)
    event = fake.retry_events[0]
    assert event["response_chars"] == 5000
    assert len(event["response_head"]) == 150 and len(event["response_tail"]) == 150
    assert len(event["error"]) <= 500
