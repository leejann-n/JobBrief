"""LLM 클라이언트: Protocol, Anthropic 구현, JSON 추출·검증·재시도."""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError
from tenacity import retry, stop_after_attempt, wait_exponential

from jobbrief.config import Settings, get_settings
from jobbrief.llm.prompt_loader import load_prompt

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

_CODE_BLOCK_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


class LLMOutputError(Exception):
    """LLM 출력이 JSON이 아니거나 스키마 검증에 실패했을 때(재시도 후에도)."""


@dataclass
class UsageCounter:
    """토큰 사용량 누적 카운터 (평가 단계의 비용 측정용)."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    # 병렬 노드(LangGraph)에서 동시에 더해도 값이 어긋나지 않도록 한다.
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def add(self, input_tokens: int, output_tokens: int) -> None:
        """호출 1건의 사용량을 더한다."""
        with self._lock:
            self.calls += 1
            self.input_tokens += input_tokens
            self.output_tokens += output_tokens

    def reset(self) -> None:
        """카운터를 0으로 되돌린다."""
        self.calls = self.input_tokens = self.output_tokens = 0


class LLMClient(Protocol):
    """LLM 클라이언트 인터페이스."""

    def complete(self, system: str, user: str, **kw: Any) -> str:
        """텍스트 응답을 반환한다."""
        ...

    def complete_json(self, system: str, user: str, schema: type[T], **kw: Any) -> T:
        """JSON 응답을 schema로 검증해 반환한다."""
        ...


def extract_json(text: str) -> Any:
    """응답에서 JSON을 추출한다. 코드블록과 앞뒤 잡글을 허용한다."""
    candidates = [m.strip() for m in _CODE_BLOCK_RE.findall(text)] + [text.strip()]
    for cand in candidates:
        try:
            return json.loads(cand)
        except json.JSONDecodeError:
            pass
    decoder = json.JSONDecoder()
    for cand in candidates:
        for i, ch in enumerate(cand):
            if ch in "{[":
                try:
                    return decoder.raw_decode(cand[i:])[0]
                except json.JSONDecodeError:
                    continue
    raise json.JSONDecodeError("JSON을 찾을 수 없습니다", text, 0)


def parse_json_output(text: str, schema: type[T]) -> T:
    """텍스트에서 JSON을 추출해 Pydantic으로 검증한다."""
    return schema.model_validate(extract_json(text))


def complete_json_with_retry(
    complete: Callable[[str, str], str], system: str, user: str, schema: type[T]
) -> T:
    """검증 실패 시 오류 메시지를 덧붙여 1회 재시도하고, 그래도 실패하면 LLMOutputError."""
    raw = complete(system, user)
    try:
        return parse_json_output(raw, schema)
    except (ValueError, ValidationError) as first:
        logger.warning("LLM 출력 검증 실패, 1회 재시도: %s", first)
        retry_user = (
            f"{user}\n\n[이전 응답의 오류]\n{first}\n"
            "위 오류를 고쳐서 스키마에 맞는 JSON 객체 하나만 다시 출력하세요."
        )
        raw = complete(system, retry_user)
        try:
            return parse_json_output(raw, schema)
        except (ValueError, ValidationError) as second:
            raise LLMOutputError(f"재시도 후에도 출력 검증 실패: {second}") from second


def load_guardrails() -> str:
    """공통 가드레일(system 블록)을 로드한다."""
    return load_prompt("shared/guardrails.md").system


class AnthropicClient:
    """Anthropic Claude API 클라이언트. 모델명은 설정(LLM_MODEL)에서만 가져온다."""

    def __init__(self, settings: Settings | None = None, client: Any | None = None) -> None:
        self.settings = settings or get_settings()
        if client is None:
            import anthropic

            key = self.settings.anthropic_api_key
            client = anthropic.Anthropic(api_key=key.get_secret_value() if key else None)
        self._client = client
        self.usage = UsageCounter()
        self._guardrails = load_guardrails()

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=10), reraise=True)
    def _call(self, system: str, user: str, **kw: Any) -> str:
        resp = self._client.messages.create(
            model=self.settings.llm_model,
            max_tokens=kw.get("max_tokens", self.settings.llm_max_tokens),
            system=f"{self._guardrails}\n\n{system}",
            messages=[{"role": "user", "content": user}],
        )
        self.usage.add(resp.usage.input_tokens, resp.usage.output_tokens)
        logger.info(
            "LLM 호출: in=%d out=%d (누적 in=%d out=%d)",
            resp.usage.input_tokens,
            resp.usage.output_tokens,
            self.usage.input_tokens,
            self.usage.output_tokens,
        )
        return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")

    def complete(self, system: str, user: str, **kw: Any) -> str:
        """텍스트 응답을 반환한다."""
        return self._call(system, user, **kw)

    def complete_json(self, system: str, user: str, schema: type[T], **kw: Any) -> T:
        """JSON 응답을 schema로 검증해 반환한다(1회 재시도)."""
        return complete_json_with_retry(lambda s, u: self._call(s, u, **kw), system, user, schema)
