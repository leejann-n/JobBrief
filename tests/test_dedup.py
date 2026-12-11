"""검색 결과 중복 제거: 본문이 거의 같으면 점수 높은 것만 남긴다."""

from __future__ import annotations

from pathlib import Path

from jobbrief.rag.chunker import chunk_sections
from jobbrief.rag.dedup import dedup_chunks, shingles, text_similarity
from jobbrief.rag.embedder import FakeEmbedder
from jobbrief.rag.report_parser import parse_report_file
from jobbrief.rag.retriever import ReportRetriever
from jobbrief.rag.store import ReportStore
from jobbrief.schemas.report import ReportRef, RetrievedChunk

FIXTURE = Path(__file__).parent / "fixtures" / "dart" / "report_sample.xml"
LIQUIDITY = (
    "유동성위험이란 당사가 금융부채와 관련된 모든 의무를 이행하는 데 "
    "어려움을 겪게 될 위험을 의미합니다. "
    "주요 유동성 공급원은 영업에서 창출한 현금 및 자본시장에서 조달한 자금입니다."
)


def _chunk(
    cid: str, text: str, score: float, path: str = "II. 사업의 내용 > 5. 위험관리"
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=cid,
        text=text,
        corp_code="1",
        corp_name="샘플",
        rcept_no="R",
        rcept_dt="20260101",
        bsns_year=2025,
        section_path=path,
        score=score,
    )


def test_similarity_is_overlap_coefficient() -> None:
    a, b = shingles("가 나 다 라 마 바"), shingles("다 라 마 바 사 아")
    assert text_similarity(a, a) == 1.0
    assert 0 < text_similarity(a, b) < 1
    assert text_similarity(a, shingles("전혀 다른 문장 입니다 정말로")) == 0.0
    assert text_similarity(a, frozenset()) == 0.0
    # 한 청크가 다른 청크에 포함되면 길이가 달라도 1.0
    assert text_similarity(shingles("나 다 라 마"), a) == 1.0


def test_near_duplicates_keep_higher_score() -> None:
    low = _chunk("A:1:0", LIQUIDITY, 0.60, "IV. 이사의 경영진단 및 분석의견 > 4. 유동성")
    high = _chunk("A:2:0", "(3) 유동성위험 " + LIQUIDITY, 0.70)
    other = _chunk(
        "A:3:0", "환율이 5% 하락하면 세전이익이 감소할 수 있으며 선물환으로 헤지합니다.", 0.65
    )
    kept = dedup_chunks([low, other, high])
    assert [c.chunk_id for c in kept] == ["A:2:0", "A:3:0"]  # 점수 내림차순, 낮은 쪽 제거
    assert dedup_chunks([low, other, high], threshold=1.01) != kept  # 임계값 1 초과면 끈다


def test_same_chunk_id_is_kept_once_and_order_is_deterministic() -> None:
    c1, c2 = (
        _chunk("A:1:0", "다른 본문 하나입니다 정말로 다릅니다", 0.5),
        _chunk("A:1:0", "다른 본문 둘 입니다", 0.9),
    )
    assert [c.score for c in dedup_chunks([c1, c2])] == [0.9]
    ties = [_chunk("B", "가나다 라마바 사아자", 0.5), _chunk("A", "차카타 파하 가나", 0.5)]
    assert [c.chunk_id for c in dedup_chunks(ties)] == ["A", "B"]


def test_retriever_dedups_and_still_fills_k(tmp_path: Path) -> None:
    ref = ReportRef(
        corp_code="00999999",
        corp_name="샘플",
        rcept_no="20260310000001",
        rcept_dt="20260310",
        report_nm="사업보고서 (2025.12)",
        bsns_year=2025,
    )
    embedder = FakeEmbedder()
    store = ReportStore(tmp_path / "c", embedder.name)
    chunks = chunk_sections(parse_report_file(FIXTURE), ref, size=250, overlap=30)
    store.replace_report(ref, chunks, embedder.embed_documents([c.embed_text for c in chunks]))
    # 같은 본문을 다른 chunk_id로 한 번 더 적재해 중복을 만든다
    dup = chunks[0].model_copy(update={"chunk_id": "20260310000001:99:0", "section_index": 99})
    store._col.add(
        ids=[dup.chunk_id],
        documents=[dup.text],
        embeddings=[embedder.embed_documents([dup.embed_text])[0]],
        metadatas=[
            {
                **store._col.get(ids=[chunks[0].chunk_id], include=["metadatas"])["metadatas"][0],
                "chunk_id": dup.chunk_id,
            }
        ],
    )
    on = ReportRetriever(store, embedder).retrieve("00999999", chunks[0].text, k=5)
    off = ReportRetriever(store, embedder, dedup_threshold=1.01).retrieve(
        "00999999", chunks[0].text, k=5
    )
    assert {dup.chunk_id, chunks[0].chunk_id} <= {c.chunk_id for c in off}
    assert len({dup.chunk_id, chunks[0].chunk_id} & {c.chunk_id for c in on}) == 1
    assert len(on) == 5  # 제거된 만큼 다음 후보로 k를 채운다
