"""색인 파이프라인: 정정본 폴백, 진행 로그, 섹션 덤프, 재색인 건너뛰기."""

from __future__ import annotations

import io
import json
import logging
import zipfile
from pathlib import Path
from typing import Any

import pytest

from jobbrief.data.dart.report_fetcher import ReportNotFoundError
from jobbrief.rag.embedder import FakeEmbedder
from jobbrief.rag.indexer import index_company_report, make_progress_logger, pick_parsed_report
from jobbrief.rag.store import ReportStore

SAMPLE = (Path(__file__).parent / "fixtures" / "dart" / "report_sample.xml").read_text(
    encoding="utf-8"
)
# 정정본인데 II. 사업의 내용이 빠진 경우(표지·확인서만 있다)
NO_CORE = (
    "<DOCUMENT><BODY><SECTION-1><TITLE>I. 회사의 개요</TITLE>"
    "<SECTION-2><TITLE>1. 회사의 개요</TITLE>"
    "<P>정정 사유만 적힌 문서입니다.</P></SECTION-2></SECTION-1></BODY></DOCUMENT>"
)
CORRECTION, ORIGINAL = "20261007000218", "20260318000826"


def _zip(rcept_no: str, xml: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"{rcept_no}.xml", xml)
    return buf.getvalue()


class FakeClient:
    def __init__(self, tmp: Path, correction_xml: str) -> None:
        self.cache_dir = tmp
        self._zips = {
            CORRECTION: _zip(CORRECTION, correction_xml),
            ORIGINAL: _zip(ORIGINAL, SAMPLE),
        }
        self.document_calls: list[str] = []

    def disclosures(self, corp_code: str, *_: Any) -> list[dict[str, str]]:
        def row(no: str, dt: str, nm: str) -> dict[str, str]:
            return {
                "corp_code": corp_code,
                "corp_name": "샘플전자",
                "rcept_no": no,
                "rcept_dt": dt,
                "report_nm": nm,
            }

        return [
            row(ORIGINAL, "20260318", "사업보고서 (2025.12)"),
            row(CORRECTION, "20261007", "[기재정정]사업보고서 (2025.12)"),
        ]

    def document(self, rcept_no: str) -> bytes | None:
        self.document_calls.append(rcept_no)
        return self._zips.get(rcept_no)


def test_correction_without_core_sections_falls_back_to_original(tmp_path: Path) -> None:
    client = FakeClient(tmp_path, NO_CORE)
    ref, sections, skipped = pick_parsed_report(client, "00999999")  # type: ignore[arg-type]
    assert ref.rcept_no == ORIGINAL and not ref.is_correction
    assert skipped == [CORRECTION]
    assert any(s.path[0].startswith("II.") for s in sections)
    assert client.document_calls == [CORRECTION, ORIGINAL]


def test_complete_correction_is_used_without_downloading_original(tmp_path: Path) -> None:
    client = FakeClient(tmp_path, SAMPLE)
    ref, _, skipped = pick_parsed_report(client, "00999999")  # type: ignore[arg-type]
    assert ref.rcept_no == CORRECTION and skipped == []
    assert client.document_calls == [CORRECTION]


def test_no_candidate_with_core_sections_raises(tmp_path: Path) -> None:
    client = FakeClient(tmp_path, NO_CORE)
    client._zips[ORIGINAL] = _zip(ORIGINAL, NO_CORE)
    with pytest.raises(ReportNotFoundError):
        pick_parsed_report(client, "00999999")  # type: ignore[arg-type]


def test_index_company_report_end_to_end(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    client = FakeClient(tmp_path / "raw", NO_CORE)
    embedder = FakeEmbedder()
    store = ReportStore(tmp_path / "chroma", embedder.name)
    with caplog.at_level(logging.INFO, logger="jobbrief.rag.indexer"):
        result = index_company_report(
            client,  # type: ignore[arg-type]
            "00999999",
            store,
            embedder,
            chunk_size=250,
            chunk_overlap=30,
            dump_dir=tmp_path / "processed",
        )
    assert result.ref.rcept_no == ORIGINAL and result.skipped_refs == [CORRECTION]
    assert result.n_chunks == store.count(ORIGINAL) > 0 and not result.reused

    progress = [r.getMessage() for r in caplog.records if "임베딩 진행" in r.getMessage()]
    assert progress and f"{result.n_chunks}/{result.n_chunks} 청크 (100%)" in progress[-1]

    dump = json.loads(
        (tmp_path / "processed" / f"sections_{ORIGINAL}.json").read_text(encoding="utf-8")
    )
    assert dump["report"]["rcept_no"] == ORIGINAL
    assert ["II. 사업의 내용", "5. 위험관리 및 파생거래"] in [s["path"] for s in dump["sections"]]
    assert result.dump_path == tmp_path / "processed" / f"sections_{ORIGINAL}.json"


def test_already_indexed_report_is_skipped_unless_reindex(tmp_path: Path) -> None:
    client = FakeClient(tmp_path / "raw", SAMPLE)
    embedder = FakeEmbedder()
    store = ReportStore(tmp_path / "chroma", embedder.name)
    kwargs: dict[str, Any] = {"chunk_size": 250, "chunk_overlap": 30}
    first = index_company_report(client, "00999999", store, embedder, **kwargs)  # type: ignore[arg-type]
    again = index_company_report(client, "00999999", store, embedder, **kwargs)  # type: ignore[arg-type]
    assert again.reused and again.n_chunks == first.n_chunks
    forced = index_company_report(client, "00999999", store, embedder, reindex=True, **kwargs)  # type: ignore[arg-type]
    assert not forced.reused and store.count() == first.n_chunks


def test_progress_logger_reports_counts(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="jobbrief.rag.indexer"):
        log = make_progress_logger()
        log(16, 64)
        log(64, 64)
    msgs = [r.getMessage() for r in caplog.records]
    assert "16/64 청크 (25%)" in msgs[0] and "64/64 청크 (100%)" in msgs[1]
