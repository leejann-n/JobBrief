"""LLM 클라이언트: Protocol, Anthropic 구현, JSON 추출·검증·재시도."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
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

# claude-sonnet-5-5가 받는 effort 값. 기본값(high)은 요청에 넣지 않는다(공식 문서: 기본값을
# 명시한 요청은 생략한 요청과 같다). 그래서 high일 때 요청은 effort 도입 전과 똑같다.
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_EFFORT = "high"


# 평가의 비용 계산용: sonnet-5-5 단가($2/$10 per MTok, 캐시 포함)에 대한 배수. 목록에 없는 모델을
# 따로 지정(`model=`)하면 단가를 모르므로 만들 수 없다.
MODEL_PRICE_MULTIPLIER: dict[str, float] = {
    "claude-sonnet-5-5": 1.0,
    "claude-opus-5-5": 2.0,  # $4/$20
}


def _check_effort(effort: str) -> str:
    """effort 값을 검증한다."""
    if effort not in EFFORT_LEVELS:
        raise ValueError(f"effort는 {EFFORT_LEVELS} 중 하나여야 합니다: {effort!r}")
    return effort


class LLMOutputError(Exception):
    """LLM 출력이 JSON이 아니거나 스키마 검증에 실패했을 때(재시도 후에도)."""


@dataclass
class UsageCounter:
    """토큰 사용량 누적 카운터 (평가 단계의 비용 측정용)."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    # 프롬프트 캐싱 토큰. API의 input_tokens에는 포함되지 않는 별도 값이다(캐싱 미적용이면 0).
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    # 병렬 노드(LangGraph)에서 동시에 더해도 값이 어긋나지 않도록 한다.
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def add(
        self,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
    ) -> None:
        """호출 1건의 사용량을 더한다."""
        with self._lock:
            self.calls += 1
            self.input_tokens += input_tokens
            self.output_tokens += output_tokens
            self.cache_read_tokens += cache_read_tokens
            self.cache_creation_tokens += cache_creation_tokens

    def snapshot(self) -> dict[str, int]:
        """현재 누적값(회차 전후 차이로 회차별 사용량을 구할 때 쓴다)."""
        with self._lock:
            return {
                "calls": self.calls,
                "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
                "cache_read_tokens": self.cache_read_tokens,
                "cache_creation_tokens": self.cache_creation_tokens,
            }

    def reset(self) -> None:
        """카운터를 0으로 되돌린다."""
        with self._lock:
            self.calls = self.input_tokens = self.output_tokens = 0
            self.cache_read_tokens = self.cache_creation_tokens = 0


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


def retry_event(first: Exception, raw: str, schema: type[BaseModel]) -> dict[str, Any]:
    """재시도 사유 기록(JSON 저장용): 오류, 첫 응답의 길이와 앞뒤 일부, 스키마 이름."""
    return {
        "schema": schema.__name__,
        "error_type": type(first).__name__,
        "error": str(first)[:500],
        "response_chars": len(raw),
        "response_head": raw[:150],
        "response_tail": raw[-150:],
    }


def complete_json_with_retry(
    complete: Callable[[str, str], str],
    system: str,
    user: str,
    schema: type[T],
    on_retry: Callable[[dict[str, Any]], None] | None = None,
) -> T:
    """검증 실패 시 오류 메시지를 덧붙여 1회 재시도하고, 그래도 실패하면 LLMOutputError.

    재시도하면 `on_retry`에 사유(`retry_event`)를 넘긴다. 첫 응답 전체는 저장하지 않는다.
    """
    raw = complete(system, user)
    try:
        return parse_json_output(raw, schema)
    except (ValueError, ValidationError) as first:
        event = retry_event(first, raw, schema)
        logger.warning(
            "LLM 출력 검증 실패, 1회 재시도: %s (%s, 응답 %d자, 끝: %r)",
            first,
            event["error_type"],
            event["response_chars"],
            event["response_tail"][-60:],
        )
        if on_retry is not None:
            on_retry(event)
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

    def __init__(
        self,
        settings: Settings | None = None,
        client: Any | None = None,
        effort: str = DEFAULT_EFFORT,
        model: str | None = None,
    ) -> None:
        """`effort`는 이 클라이언트의 기본 추론 강도다. 호출마다 `effort=` kw로 바꿀 수 있다.

        설정 파일 값은 읽지 않는다. 브리프 그래프용은 `make_brief_client`가 설정에서 읽어 넘기고,
        judge 같은 나머지 클라이언트는 항상 기본값(high)이다. `model`을 주면 이 클라이언트만
        그 모델을 쓴다(평가의 다른 모델 judge 전용, 없으면 `LLM_MODEL`).
        """
        self.settings = settings or get_settings()
        self.effort = _check_effort(effort)
        self.model = model or self.settings.llm_model
        self.price_multiplier = MODEL_PRICE_MULTIPLIER.get(self.model, 1.0)
        self.call_log: list[dict[str, Any]] = []  # 호출마다 라벨·토큰(추론 포함)·시간(실험용)
        if client is None:
            import anthropic

            key = self.settings.anthropic_api_key
            client = anthropic.Anthropic(api_key=key.get_secret_value() if key else None)
        self._client = client
        self.usage = UsageCounter()
        self.retry_events: list[dict[str, Any]] = []  # 재시도 사유(평가 결과에 저장하는 용도)
        self._last = threading.local()  # 스레드마다 직전 호출의 stop_reason·출력 토큰
        self._guardrails = load_guardrails()

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=10), reraise=True)
    def _call(self, system: str, user: str, **kw: Any) -> str:
        effort = kw.get("effort", self.effort)  # 값 검증은 complete·complete_json에서(재시도 전)
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": kw.get("max_tokens", self.settings.llm_max_tokens),
            "system": f"{self._guardrails}\n\n{system}",
            "messages": [{"role": "user", "content": user}],
        }
        if effort != DEFAULT_EFFORT:
            request["output_config"] = {"effort": effort}
        started = time.perf_counter()
        resp = self._client.messages.create(**request)
        seconds = time.perf_counter() - started
        details = getattr(resp.usage, "output_tokens_details", None)
        self.call_log.append(
            {
                "label": kw.get("label"),
                "effort": effort,
                "input_tokens": resp.usage.input_tokens,
                "output_tokens": resp.usage.output_tokens,
                "thinking_tokens": getattr(details, "thinking_tokens", 0) or 0,
                "stop_reason": getattr(resp, "stop_reason", None),
                "seconds": round(seconds, 2),
            }
        )
        self.usage.add(
            resp.usage.input_tokens,
            resp.usage.output_tokens,
            getattr(resp.usage, "cache_read_input_tokens", None) or 0,
            getattr(resp.usage, "cache_creation_input_tokens", None) or 0,
        )
        logger.info(
            "LLM 호출: in=%d out=%d (누적 in=%d out=%d)",
            resp.usage.input_tokens,
            resp.usage.output_tokens,
            self.usage.input_tokens,
            self.usage.output_tokens,
        )
        self._last.info = {
            "stop_reason": getattr(resp, "stop_reason", None),
            "output_tokens": resp.usage.output_tokens,
            "max_tokens": kw.get("max_tokens", self.settings.llm_max_tokens),
        }
        return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")

    def _record_retry(self, event: dict[str, Any]) -> None:
        """재시도 사유에 직전 호출의 stop_reason·토큰을 붙여 기록하고 로그를 남긴다."""
        event = {**event, **getattr(self._last, "info", {})}
        self.retry_events.append(event)
        logger.warning(
            "재시도 사유: stop_reason=%s out=%s/%s",
            event.get("stop_reason"),
            event.get("output_tokens"),
            event.get("max_tokens"),
        )

    def complete(self, system: str, user: str, **kw: Any) -> str:
        """텍스트 응답을 반환한다."""
        if "effort" in kw:
            _check_effort(kw["effort"])
        return self._call(system, user, **kw)

    def complete_json(self, system: str, user: str, schema: type[T], **kw: Any) -> T:
        """JSON 응답을 schema로 검증해 반환한다(1회 재시도, 사유는 `retry_events`에 기록)."""
        if "effort" in kw:
            _check_effort(kw["effort"])
        return complete_json_with_retry(
            lambda s, u: self._call(s, u, **{"label": schema.__name__, **kw}),
            system,
            user,
            schema,
            self._record_retry,
        )


def make_brief_client(
    settings: Settings | None = None,
    effort: str | None = None,
    client: Any | None = None,
) -> AnthropicClient:
    """브리프 그래프용 클라이언트. effort는 인자, 없으면 설정(`LLM_EFFORT_BRIEF`, 기본 high)."""
    settings = settings or get_settings()
    return AnthropicClient(settings, client=client, effort=effort or settings.llm_effort_brief)
