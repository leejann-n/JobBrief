"""effort(추론 강도): 기본(high)은 요청을 바꾸지 않고, 낮추면 output_config로 간다(가짜 SDK)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel

from jobbrief.config import Settings
from jobbrief.llm.client import AnthropicClient, make_brief_client


class Out(BaseModel):
    name: str


class _Block:
    type = "text"
    text = '{"name": "a"}'


class _Details:
    thinking_tokens = 5


class _Usage:
    input_tokens = 10
    output_tokens = 7
    output_tokens_details = _Details()


class _Resp:
    usage = _Usage()
    content = [_Block()]
    stop_reason = "end_turn"


class _Messages:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def create(self, **kw: Any) -> _Resp:
        self.requests.append(kw)
        return _Resp()


class _SDK:
    def __init__(self) -> None:
        self.messages = _Messages()


def _client(settings: Settings, **kw: Any) -> tuple[AnthropicClient, _SDK]:
    sdk = _SDK()
    return AnthropicClient(settings, client=sdk, **kw), sdk


def test_default_effort_sends_no_output_config(settings: Settings) -> None:
    client, sdk = _client(settings)
    client.complete("s", "u")
    assert set(sdk.messages.requests[0]) == {"model", "max_tokens", "system", "messages"}


def test_explicit_high_is_identical_to_default(settings: Settings) -> None:
    client, sdk = _client(settings, effort="high")
    client.complete("s", "u")
    assert "output_config" not in sdk.messages.requests[0]


def test_low_effort_goes_to_output_config(settings: Settings) -> None:
    client, sdk = _client(settings, effort="low")
    client.complete("s", "u")
    assert sdk.messages.requests[0]["output_config"] == {"effort": "low"}
    assert "thinking" not in sdk.messages.requests[0]


def test_per_call_effort_overrides_client_effort(settings: Settings) -> None:
    client, sdk = _client(settings, effort="low")
    client.complete("s", "u", effort="medium")
    client.complete("s", "u", effort="high")
    assert sdk.messages.requests[0]["output_config"] == {"effort": "medium"}
    assert "output_config" not in sdk.messages.requests[1]


def test_unknown_effort_is_rejected(settings: Settings) -> None:
    with pytest.raises(ValueError, match="effort"):
        AnthropicClient(settings, client=_SDK(), effort="adaptive")
    client, _ = _client(settings)
    with pytest.raises(ValueError, match="effort"):
        client.complete("s", "u", effort="turbo")


def test_call_log_records_thinking_tokens_label_and_effort(settings: Settings) -> None:
    client, _ = _client(settings, effort="medium")
    client.complete_json("s", "u", Out)
    (entry,) = client.call_log
    assert entry["label"] == "Out" and entry["effort"] == "medium"
    assert (entry["input_tokens"], entry["output_tokens"], entry["thinking_tokens"]) == (10, 7, 5)
    assert entry["stop_reason"] == "end_turn" and entry["seconds"] >= 0


def test_missing_thinking_details_count_as_zero(settings: Settings) -> None:
    class Usage:
        input_tokens = 1
        output_tokens = 2

    class Resp(_Resp):
        usage = Usage()

    class Messages(_Messages):
        def create(self, **kw: Any) -> _Resp:
            return Resp()

    sdk = _SDK()
    sdk.messages = Messages()
    client = AnthropicClient(settings, client=sdk)
    client.complete("s", "u")
    assert client.call_log[0]["thinking_tokens"] == 0


def test_settings_default_for_brief_effort_is_high() -> None:
    assert Settings.model_fields["llm_effort_brief"].default == "high"


def test_make_brief_client_uses_setting_and_judge_client_ignores_it(settings: Settings) -> None:
    low = settings.model_copy(update={"llm_effort_brief": "low"})
    assert make_brief_client(low, client=_SDK()).effort == "low"
    assert make_brief_client(low, effort="medium", client=_SDK()).effort == "medium"
    assert AnthropicClient(low, client=_SDK()).effort == "high"  # judge 등 그 밖의 클라이언트
