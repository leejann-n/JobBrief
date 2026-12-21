"""임베더: FakeEmbedder 결정성, 진행 콜백, 로컬 e5 접두어, OpenAI 응답 처리."""

from __future__ import annotations

import json
import sys

import httpx
import pytest

from jobbrief.config import Settings
from jobbrief.rag.embedder import FakeEmbedder, LocalEmbedder, OpenAIEmbedder, get_embedder


def _cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_fake_embedder_is_deterministic_and_normalized() -> None:
    emb = FakeEmbedder()
    a1, a2 = emb.embed_query("환율 변동 위험"), emb.embed_query("환율 변동 위험")
    assert a1 == a2
    assert abs(_cos(a1, a1) - 1.0) < 1e-9
    assert emb.embed_documents(["환율 변동 위험"])[0] == a1


def test_fake_embedder_similarity_follows_overlap() -> None:
    emb = FakeEmbedder()
    q = emb.embed_query("환율 위험")
    near = emb.embed_query("환율 변동에 따른 위험")
    far = emb.embed_query("배당 정책 설명")
    assert _cos(q, near) > _cos(q, far)


def test_embed_documents_reports_progress() -> None:
    calls: list[tuple[int, int]] = []
    FakeEmbedder().embed_documents(
        [f"문장 {i}" for i in range(40)], lambda d, t: calls.append((d, t))
    )
    assert calls[-1] == (40, 40)
    assert [d for d, _ in calls] == sorted(d for d, _ in calls)


def test_local_embedder_e5_prefixes_without_loading_model() -> None:
    e5 = LocalEmbedder("intfloat/multilingual-e5-small")
    assert e5._query_prefix == "query: " and e5._doc_prefix == "passage: "
    assert e5._model is None  # 지연 로딩
    bge = LocalEmbedder("BAAI/bge-m3")
    assert bge._query_prefix == "" and bge._doc_prefix == ""
    assert bge.name == "local:BAAI/bge-m3"


def test_local_embedder_without_extra_explains_how_to_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """sentence-transformers(local-embedding extra)가 없으면 설치 방법을 알려 준다."""
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)  # import하면 ImportError
    emb = LocalEmbedder("BAAI/bge-m3")
    with pytest.raises(ImportError, match=r"uv sync --extra local-embedding"):
        emb.embed_query("환율")


def test_openai_embedder_batches_and_orders_by_index() -> None:
    seen: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer test-key"
        inputs = json.loads(request.content)["input"]
        seen.append(inputs)
        data = [{"index": i, "embedding": [float(len(t)), 0.0]} for i, t in enumerate(inputs)]
        return httpx.Response(200, json={"data": list(reversed(data))})  # 일부러 순서를 뒤집음

    emb = OpenAIEmbedder(
        "text-embedding-3-small",
        api_key="test-key",
        batch_size=2,
        transport=httpx.MockTransport(handler),
    )
    calls: list[tuple[int, int]] = []
    vectors = emb.embed_documents(["a", "bb", "ccc"], lambda d, t: calls.append((d, t)))
    assert vectors == [[1.0, 0.0], [2.0, 0.0], [3.0, 0.0]]
    assert [len(s) for s in seen] == [2, 1]
    assert calls == [(2, 3), (3, 3)]


def test_openai_embedder_requires_key() -> None:
    with pytest.raises(ValueError):
        OpenAIEmbedder("m", api_key="")


def test_get_embedder_by_provider() -> None:
    local = get_embedder(
        Settings(_env_file=None, embedding_provider="local", embedding_model="x/y")
    )
    assert isinstance(local, LocalEmbedder)
    with pytest.raises(ValueError):
        get_embedder(Settings(_env_file=None, embedding_provider="nope"))
