"""테스트용 가짜 LLM 클라이언트."""

from __future__ import annotations

from typing import Any

from jobbrief.llm.client import T, UsageCounter, complete_json_with_retry


class FakeLLMClient:
    """미리 등록한 응답을 순서대로(list) 또는 키 부분문자열로(dict) 반환한다."""

    def __init__(self, responses: list[str] | dict[str, str]) -> None:
        self._responses = responses
        self._index = 0
        self.calls: list[tuple[str, str]] = []
        self.usage = UsageCounter()
        self.retry_events: list[dict[str, Any]] = []

    def complete(self, system: str, user: str, **kw: Any) -> str:
        """등록된 응답을 반환하고 호출을 기록한다."""
        self.calls.append((system, user))
        self.usage.add(0, 0)
        if isinstance(self._responses, dict):
            for key, value in self._responses.items():
                if key in user or key in system:
                    return value
            raise KeyError(f"등록된 응답 키와 일치하지 않는 호출: {user[:80]!r}")
        if self._index >= len(self._responses):
            raise IndexError("FakeLLMClient: 등록된 응답이 소진되었습니다")
        value = self._responses[self._index]
        self._index += 1
        return value

    def complete_json(self, system: str, user: str, schema: type[T], **kw: Any) -> T:
        """실제 클라이언트와 같은 검증·재시도 경로를 사용한다."""
        return complete_json_with_retry(
            self.complete, system, user, schema, self.retry_events.append
        )
