"""색인→검색 왕복(FakeEmbedder), 재색인, 출처 변환, 리스크 검색, 모델 불일치."""

from __future__ import annotations

from pathlib import Path

import pytest

from jobbrief.rag.chunker import chunk_sections
from jobbrief.rag.embedder import FakeEmbedder
from jobbrief.rag.report_parser import parse_report_file
from jobbrief.rag.retriever import RISK_QUERIES, ReportRetriever
from jobbrief.rag.store import EmbeddingMismatchError, ReportStore
from jobbrief.schemas.report import ReportRef

FIXTURE = Path(__file__).parent / "fixtures" / "dart" / "report_sample.xml"


def _ref(rcept_no: str = "20260310000001", year: int = 2025, dt: str = "20260310") -> ReportRef:
    return ReportRef(
        corp_code="00999999",
        corp_name="샘플전자",
        rcept_no=rcept_no,
        rcept_dt=dt,
        report_nm=f"사업보고서 ({year}.12)",
        bsns_year=year,
    )


def _index(store: ReportStore, embedder: FakeEmbedder, ref: ReportRef, size: int = 250) -> int:
    chunks = chunk_sections(parse_report_file(FIXTURE), ref, size=size, overlap=30)
    vectors = embedder.embed_documents([c.embed_text for c in chunks])
    return store.replace_report(ref, chunks, vectors)


@pytest.fixture
def embedder() -> FakeEmbedder:
    return FakeEmbedder()


@pytest.fixture
def store(tmp_path: Path, embedder: FakeEmbedder) -> ReportStore:
    return ReportStore(tmp_path / "chroma", embedder.name)


def test_index_then_retrieve_roundtrip(store: ReportStore, embedder: FakeEmbedder) -> None:
    n = _index(store, embedder, _ref())
    assert n > 3 and store.count() == n
    retriever = ReportRetriever(store, embedder)
    hits = retriever.retrieve("00999999", "환율 변동 위험과 선물환 헤지", k=3)
    assert 1 <= len(hits) <= 3
    top = hits[0]
    assert top.section_path == "II. 사업의 내용 > 5. 위험관리 및 파생거래"
    assert "환율" in top.text
    assert top.score >= hits[-1].score  # 유사도 내림차순
    assert top.corp_name == "샘플전자" and top.bsns_year == 2025


def test_retrieved_chunk_converts_to_citation(store: ReportStore, embedder: FakeEmbedder) -> None:
    _index(store, embedder, _ref())
    hit = ReportRetriever(store, embedder).retrieve("00999999", "소송 우발부채", k=1)[0]
    cite = hit.to_citation()
    assert cite.source_type == "business_report"
    assert cite.ref == hit.chunk_id and hit.chunk_id.startswith("20260310000001:")
    assert cite.date == "2026-03-10"
    assert cite.title.startswith("II. 사업의 내용 > 5. 위험관리 및 파생거래")
    assert cite.snippet is not None and len(cite.snippet) <= 200


def test_chunk_metadata_is_stored(store: ReportStore, embedder: FakeEmbedder) -> None:
    _index(store, embedder, _ref())
    got = store._col.get(limit=1, include=["metadatas"])["metadatas"][0]
    assert {"corp_code", "corp_name", "rcept_no", "bsns_year", "section_path", "chunk_id"} <= set(
        got
    )
    assert "subheading" in got and got["embedding_model"] == embedder.name


def test_reindex_same_rcept_no_replaces_chunks(store: ReportStore, embedder: FakeEmbedder) -> None:
    first = _index(store, embedder, _ref(), size=100)
    second = _index(store, embedder, _ref(), size=1000)  # 청크 크기를 바꿔 다시 색인
    assert second < first
    assert store.count() == second  # 이전 청크가 남지 않는다
    assert store.has_report("20260310000001") and not store.has_report("없음")


def test_retrieve_uses_latest_report_only(store: ReportStore, embedder: FakeEmbedder) -> None:
    _index(store, embedder, _ref("20250310000001", 2024, "20250310"))
    _index(store, embedder, _ref("20260310000001", 2025, "20260310"))
    retriever = ReportRetriever(store, embedder)
    assert store.latest_rcept_no("00999999") == "20260310000001"
    assert {h.rcept_no for h in retriever.retrieve("00999999", "환율 위험", k=5)} == {
        "20260310000001"
    }
    old = retriever.retrieve("00999999", "환율 위험", k=5, rcept_no="20250310000001")
    assert {h.rcept_no for h in old} == {"20250310000001"}


def test_section_filter(store: ReportStore, embedder: FakeEmbedder) -> None:
    _index(store, embedder, _ref())
    retriever = ReportRetriever(store, embedder)
    hits = retriever.retrieve("00999999", "배당 환율 위험", k=3, section_filter="III. 재무")
    assert hits and all("III. 재무" in h.section_path for h in hits)
    assert retriever.retrieve("00999999", "환율", k=3, section_filter="없는 섹션") == []


def test_unknown_corp_returns_empty(store: ReportStore, embedder: FakeEmbedder) -> None:
    _index(store, embedder, _ref())
    assert ReportRetriever(store, embedder).retrieve("00000000", "환율") == []


def test_retrieve_risks_merges_and_dedups(store: ReportStore, embedder: FakeEmbedder) -> None:
    _index(store, embedder, _ref())
    retriever = ReportRetriever(store, embedder)
    risks = retriever.retrieve_risks("00999999", k_per_query=3)
    ids = [r.chunk_id for r in risks]
    assert len(ids) == len(set(ids))  # 중복 제거
    assert len(ids) <= len(RISK_QUERIES) * 3
    assert [r.score for r in risks] == sorted((r.score for r in risks), reverse=True)
    assert any("환율" in r.text for r in risks)


def test_embedding_model_mismatch_is_rejected(tmp_path: Path, embedder: FakeEmbedder) -> None:
    _index(ReportStore(tmp_path / "c", embedder.name), embedder, _ref())
    other = ReportStore(tmp_path / "c", "local:other-model")
    with pytest.raises(EmbeddingMismatchError):
        other.query([0.0] * 256, "20260310000001", 3)
