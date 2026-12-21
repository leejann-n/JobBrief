"""사업보고서 색인 파이프라인: 후보 선택(정정본 폴백) → 파싱 → 청킹 → 임베딩 → 적재."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel

from jobbrief.data.dart.client import DartClient
from jobbrief.data.dart.report_fetcher import (
    ReportNotFoundError,
    download_report,
    find_business_report_candidates,
)
from jobbrief.rag.chunker import chunk_sections
from jobbrief.rag.embedder import Embedder
from jobbrief.rag.report_parser import DEFAULT_CHAPTERS, has_core_sections, parse_report_file
from jobbrief.rag.store import ReportStore
from jobbrief.schemas.report import Chunk, ReportRef, Section

logger = logging.getLogger(__name__)


class IndexResult(BaseModel):
    """색인 결과 요약."""

    ref: ReportRef
    n_sections: int
    n_chunks: int
    skipped_refs: list[str] = []  # 핵심 섹션이 없어 건너뛴 후보(접수번호)
    dump_path: Path | None = None
    reused: bool = False  # 이미 색인되어 있어 재색인하지 않음


def make_progress_logger(started: float | None = None) -> Callable[[int, int], None]:
    """'처리한 청크 수 / 전체'를 로그로 남기는 콜백(경과·남은 시간 포함)."""
    t0 = started if started is not None else time.perf_counter()

    def log(done: int, total: int) -> None:
        elapsed = time.perf_counter() - t0
        eta = elapsed / done * (total - done) if done else 0.0
        logger.info(
            "임베딩 진행: %d/%d 청크 (%d%%), 경과 %.0f초, 남은 시간 약 %.0f초",
            done,
            total,
            round(done / total * 100) if total else 100,
            elapsed,
            eta,
        )

    return log


def pick_parsed_report(
    client: DartClient,
    corp_code: str,
    *,
    include_financial_detail: bool = False,
    chapters: frozenset[str] | None = DEFAULT_CHAPTERS,
) -> tuple[ReportRef, list[Section], list[str]]:
    """후보를 순서대로 내려받아 파싱하고 핵심 섹션이 있는 첫 보고서를 고른다.

    반환: (선택된 보고서, 섹션 목록, 핵심 섹션이 없어 건너뛴 접수번호 목록)
    """
    candidates = find_business_report_candidates(client, corp_code)
    if not candidates:
        raise ReportNotFoundError(f"사업보고서를 찾지 못했습니다: corp_code={corp_code}")
    skipped: list[str] = []
    for ref in candidates:
        path = download_report(client, ref.rcept_no)
        sections = parse_report_file(
            path, include_financial_detail=include_financial_detail, chapters=chapters
        )
        if has_core_sections(sections):
            return ref, sections, skipped
        logger.warning(
            "%s(%s)에 핵심 섹션(II. 사업의 내용)이 없어 다음 후보로 폴백합니다.",
            ref.rcept_no,
            ref.report_nm,
        )
        skipped.append(ref.rcept_no)
    raise ReportNotFoundError(
        f"핵심 섹션이 있는 사업보고서가 없습니다: {[c.rcept_no for c in candidates]}"
    )


def dump_sections(ref: ReportRef, sections: list[Section], out_dir: Path) -> Path:
    """사람이 확인할 수 있게 섹션 트리를 `sections_{rcept_no}.json`으로 저장한다."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"sections_{ref.rcept_no}.json"
    payload = {
        "report": ref.model_dump(),
        "sections": [
            {
                "index": i,
                "path": s.path,
                "n_chars": s.n_chars,
                "n_tables": len(s.tables),
                "blocks": [b.model_dump() for b in s.blocks],
            }
            for i, s in enumerate(sections)
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def embed_chunks(chunks: list[Chunk], embedder: Embedder) -> list[list[float]]:
    """청크 임베딩(헤더 포함). 진행 상황을 로그로 남긴다."""
    logger.info("임베딩 시작: %d청크 (%s)", len(chunks), embedder.name)
    started = time.perf_counter()
    vectors = embedder.embed_documents(
        [c.embed_text for c in chunks], make_progress_logger(started)
    )
    logger.info("임베딩 완료: %d청크, %.1f초", len(chunks), time.perf_counter() - started)
    return vectors


def index_company_report(
    client: DartClient,
    corp_code: str,
    store: ReportStore,
    embedder: Embedder,
    *,
    chunk_size: int = 900,
    chunk_overlap: int = 120,
    include_financial_detail: bool = False,
    chapters: frozenset[str] | None = DEFAULT_CHAPTERS,
    dump_dir: Path | None = None,
    reindex: bool = False,
) -> IndexResult:
    """회사의 최신 사업보고서를 색인한다. 이미 색인된 접수번호는 `reindex`가 아니면 건너뛴다.

    chapters: 색인할 장 번호 집합(기본 II·IV·XI). None이면 모든 장.
    """
    ref, sections, skipped = pick_parsed_report(
        client, corp_code, include_financial_detail=include_financial_detail, chapters=chapters
    )
    logger.info("대상 보고서: %s %s (접수일 %s)", ref.rcept_no, ref.report_nm, ref.rcept_dt)
    dump_path = dump_sections(ref, sections, dump_dir) if dump_dir else None
    if store.has_report(ref.rcept_no) and not reindex:
        n = store.count(ref.rcept_no)
        logger.info("이미 색인됨(%d청크): 재색인하려면 reindex를 켜세요.", n)
        return IndexResult(
            ref=ref,
            n_sections=len(sections),
            n_chunks=n,
            skipped_refs=skipped,
            dump_path=dump_path,
            reused=True,
        )
    chunks = chunk_sections(sections, ref, size=chunk_size, overlap=chunk_overlap)
    logger.info("파싱·청킹: 섹션 %d개 → 청크 %d개", len(sections), len(chunks))
    vectors = embed_chunks(chunks, embedder)
    store.replace_report(ref, chunks, vectors)
    return IndexResult(
        ref=ref,
        n_sections=len(sections),
        n_chunks=len(chunks),
        skipped_refs=skipped,
        dump_path=dump_path,
    )
