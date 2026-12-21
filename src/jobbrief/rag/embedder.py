"""임베딩 추상화: 로컬(sentence-transformers), OpenAI API, 테스트용 해시 임베더."""

from __future__ import annotations

import hashlib
import logging
import math
import threading
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, Protocol

import httpx
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

if TYPE_CHECKING:
    from jobbrief.config import Settings

logger = logging.getLogger(__name__)

ProgressFn = Callable[[int, int], None]  # (처리한 개수, 전체 개수)


class Embedder(Protocol):
    """텍스트 → 벡터. 같은 `name`의 벡터끼리만 비교할 수 있다."""

    name: str

    def embed_documents(
        self, texts: Sequence[str], on_progress: ProgressFn | None = None
    ) -> list[list[float]]:
        """문서(청크) 임베딩. 입력 순서를 유지한다."""
        ...

    def embed_query(self, text: str) -> list[float]:
        """질의 임베딩."""
        ...


def _batches_by_length(texts: Sequence[str], batch_size: int) -> list[list[int]]:
    """길이순으로 정렬해 패딩 낭비를 줄인 배치(인덱스 목록)."""
    order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
    return [order[i : i + batch_size] for i in range(0, len(order), batch_size)]


class LocalEmbedder:
    """sentence-transformers 로컬 모델. 첫 사용 시 로드하며 걸린 시간을 로그로 남긴다."""

    def __init__(
        self,
        model_name: str = "BAAI/bge-m3",
        *,
        batch_size: int = 16,
        max_seq_length: int = 768,
        device: str | None = None,
    ) -> None:
        self.name = f"local:{model_name}"
        self.model_name = model_name
        self.batch_size = batch_size
        self.max_seq_length = max_seq_length
        self.device = device
        self._model: Any = None
        self._load_lock = threading.Lock()
        # e5 계열은 질의/문서 접두어("query: ", "passage: ")가 필요하다.
        is_e5 = "e5" in model_name.lower()
        self._query_prefix = "query: " if is_e5 else ""
        self._doc_prefix = "passage: " if is_e5 else ""

    def _load(self) -> Any:
        with self._load_lock:  # 사전 로드 스레드와 검색 노드가 겹쳐도 한 번만 로드한다
            return self._load_locked()

    def _load_locked(self) -> Any:
        if self._model is None:
            started = time.perf_counter()
            logger.info(
                "임베딩 모델 로드 시작: %s (첫 실행은 다운로드로 오래 걸릴 수 있음)",
                self.model_name,
            )
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError as exc:
                raise ImportError(
                    "로컬 임베딩에는 sentence-transformers(torch 포함)가 필요합니다. "
                    "`uv sync --extra local-embedding`으로 설치하세요."
                ) from exc

            model = SentenceTransformer(self.model_name, device=self.device)
            model.max_seq_length = self.max_seq_length
            self._model = model
            logger.info(
                "임베딩 모델 로드 완료: %s, device=%s, %.1f초",
                self.model_name,
                model.device,
                time.perf_counter() - started,
            )
        return self._model

    def _encode(self, texts: list[str]) -> list[list[float]]:
        model = self._load()
        vectors = model.encode(
            texts, batch_size=len(texts), normalize_embeddings=True, show_progress_bar=False
        )
        return [list(map(float, v)) for v in vectors]

    def embed_documents(
        self, texts: Sequence[str], on_progress: ProgressFn | None = None
    ) -> list[list[float]]:
        """배치 단위로 인코딩하고 배치마다 진행 상황을 알린다."""
        self._load()
        out: list[list[float]] = [[] for _ in texts]
        done = 0
        for idxs in _batches_by_length(texts, self.batch_size):
            vectors = self._encode([self._doc_prefix + texts[i] for i in idxs])
            for i, vec in zip(idxs, vectors, strict=True):
                out[i] = vec
            done += len(idxs)
            if on_progress:
                on_progress(done, len(texts))
        return out

    def embed_query(self, text: str) -> list[float]:
        return self._encode([self._query_prefix + text])[0]


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.TransportError):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (
        429,
        500,
        502,
        503,
    )


class OpenAIEmbedder:
    """OpenAI 임베딩 API(httpx). 키는 인자/설정에서만 읽고 로그에 남기지 않는다."""

    URL = "https://api.openai.com/v1/embeddings"

    def __init__(
        self,
        model_name: str = "text-embedding-3-small",
        *,
        api_key: str,
        batch_size: int = 64,
        timeout: float = 60.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("OPENAI_API_KEY가 설정되지 않았습니다(.env 확인)")
        self.name = f"openai:{model_name}"
        self.model_name = model_name
        self.batch_size = batch_size
        self._http = httpx.Client(
            timeout=timeout, transport=transport, headers={"Authorization": f"Bearer {api_key}"}
        )

    @retry(
        retry=retry_if_exception(_is_retryable),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, max=10),
        reraise=True,
    )
    def _post(self, inputs: list[str]) -> list[list[float]]:
        response = self._http.post(self.URL, json={"model": self.model_name, "input": inputs})
        response.raise_for_status()
        data = sorted(response.json()["data"], key=lambda d: d["index"])
        return [d["embedding"] for d in data]

    def embed_documents(
        self, texts: Sequence[str], on_progress: ProgressFn | None = None
    ) -> list[list[float]]:
        out: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            out.extend(self._post(list(texts[start : start + self.batch_size])))
            if on_progress:
                on_progress(len(out), len(texts))
        return out

    def embed_query(self, text: str) -> list[float]:
        return self._post([text])[0]


class FakeEmbedder:
    """테스트용: 문자 2-gram을 해시해 만든 결정적 벡터. 글자가 겹칠수록 유사도가 높다."""

    def __init__(self, dim: int = 256) -> None:
        self.name = f"fake:{dim}"
        self.dim = dim

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        compact = "".join(text.split())
        for i in range(len(compact) - 1):
            digest = hashlib.sha1(compact[i : i + 2].encode("utf-8")).digest()
            vec[int.from_bytes(digest[:4], "big") % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(
        self, texts: Sequence[str], on_progress: ProgressFn | None = None
    ) -> list[list[float]]:
        out: list[list[float]] = []
        for i, text in enumerate(texts, start=1):
            out.append(self._vector(text))
            if on_progress and (i % 16 == 0 or i == len(texts)):
                on_progress(i, len(texts))
        return out

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


def get_embedder(settings: Settings | None = None) -> Embedder:
    """설정(EMBEDDING_PROVIDER/EMBEDDING_MODEL)에 맞는 임베더를 만든다."""
    if settings is None:
        from jobbrief.config import get_settings

        settings = get_settings()
    provider = settings.embedding_provider.lower()
    if provider == "local":
        return LocalEmbedder(
            settings.embedding_model,
            batch_size=settings.embedding_batch_size,
            max_seq_length=settings.embedding_max_seq_length,
        )
    if provider == "openai":
        key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else ""
        return OpenAIEmbedder(settings.embedding_model, api_key=key)
    raise ValueError(f"알 수 없는 EMBEDDING_PROVIDER: {settings.embedding_provider!r}")
