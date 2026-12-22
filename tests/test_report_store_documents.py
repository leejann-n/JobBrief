"""ReportStore.all_documents: 공개 전 발췌 검사용 본문 조회."""

from __future__ import annotations

from pathlib import Path

from jobbrief.rag.store import ReportStore
from jobbrief.schemas.report import Chunk, ReportRef


def _chunk(rcept: str, idx: int, text: str) -> Chunk:
    return Chunk(
        chunk_id=f"{rcept}:1:{idx}",
        rcept_no=rcept,
        section_index=1,
        chunk_index=idx,
        section_path=["II. 사업의 내용"],
        text=text,
        header="[가짜]",
    )


def _ref(corp: str, rcept: str) -> ReportRef:
    return ReportRef(
        corp_code=corp,
        corp_name="가짜",
        rcept_no=rcept,
        rcept_dt="20260101",
        report_nm="사업보고서 (2025.12)",
        bsns_year=2025,
    )


def test_all_documents_returns_bodies_filtered_by_company(tmp_path: Path) -> None:
    store = ReportStore(tmp_path, "fake:2")
    store.replace_report(
        _ref("A1", "r1"),
        [_chunk("r1", 0, "가 본문"), _chunk("r1", 1, "나 본문")],
        [[1.0, 0.0], [0.0, 1.0]],
    )
    store.replace_report(_ref("B2", "r2"), [_chunk("r2", 0, "다 본문")], [[1.0, 1.0]])
    assert sorted(store.all_documents()) == ["가 본문", "나 본문", "다 본문"]
    assert sorted(store.all_documents(["A1"])) == ["가 본문", "나 본문"]
    assert store.all_documents(["없는회사"]) == []
