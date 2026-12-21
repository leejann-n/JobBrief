"""회사의 최신 사업보고서를 내려받아 파싱·색인하고 검색 결과를 보여준다."""

from __future__ import annotations

import argparse
import logging
import sys

from jobbrief.config import ensure_dirs, get_settings
from jobbrief.data.dart.client import DartClient, DartError
from jobbrief.data.dart.corp_codes import load_corp_codes, pick_unique_candidate, search_company
from jobbrief.db.connection import connect
from jobbrief.logging_setup import setup_logging
from jobbrief.rag.embedder import get_embedder
from jobbrief.rag.indexer import index_company_report
from jobbrief.rag.report_parser import parse_chapters
from jobbrief.rag.retriever import ReportRetriever
from jobbrief.rag.store import ReportStore
from jobbrief.schemas.report import RetrievedChunk

logger = logging.getLogger("build_index")

SAMPLE_QUERY = "주요 위험 요인"
SAMPLE_COUNT = 3
PREVIEW_CHARS = 150


def _resolve_corp_code(args: argparse.Namespace, client: DartClient) -> str | None:
    """--corp 이름을 고유번호로 바꾼다. 후보가 여러 개이면 목록을 출력하고 None."""
    if args.corp_code:
        return args.corp_code
    conn = connect()
    try:
        count = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
        if args.refresh_corp_codes or count == 0:
            load_corp_codes(client, conn)
        candidates = search_company(conn, args.corp)
    finally:
        conn.close()
    chosen = pick_unique_candidate(candidates)
    if chosen is None:
        print(f"'{args.corp}' 후보가 {len(candidates)}개입니다. --corp-code로 지정하세요.")
        for c in candidates:
            print(
                f"  {c.corp_code}  {c.corp_name}  ({c.stock_code or '비상장'})  "
                f"[{c.match_type} {c.score}]"
            )
        return None
    logger.info("자동 선택: %s (%s)", chosen.corp_name, chosen.match_type)
    return chosen.corp_code


def _print_hits(hits: list[RetrievedChunk]) -> None:
    for rank, hit in enumerate(hits, start=1):
        body = " ".join(hit.text.split())
        preview = body[:PREVIEW_CHARS] + ("…" if len(body) > PREVIEW_CHARS else "")
        print(f"[{rank}] score={hit.score:.3f}  {hit.location}")
        print(f"    출처: {hit.chunk_id} (접수일 {hit.rcept_dt})")
        print(f"    {preview}")


def main(argv: list[str] | None = None) -> int:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--corp", help="회사명")
    group.add_argument("--corp-code", help="DART 고유번호 8자리 (예: 00126380)")
    parser.add_argument("--query", help="색인 후 바로 검색해 볼 질문")
    parser.add_argument("--k", type=int, default=5, help="--query 검색 결과 수 (기본 5)")
    parser.add_argument(
        "--section", help="--query 검색을 이 문자열이 섹션 경로에 포함된 청크로 제한"
    )
    parser.add_argument(
        "--chapters",
        help="색인할 장(예: II,IV,XI,III 또는 all). 기본은 INDEX_CHAPTERS. II는 항상 포함",
    )
    parser.add_argument("--reindex", action="store_true", help="이미 색인된 보고서도 다시 색인")
    parser.add_argument(
        "--include-financial-detail",
        action="store_true",
        help="재무제표 본문·주석·XII. 상세표도 색인(기본 제외)",
    )
    parser.add_argument("--refresh-corp-codes", action="store_true")
    args = parser.parse_args(argv)

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    settings = get_settings()
    setup_logging()
    ensure_dirs(settings)
    try:
        chapters = parse_chapters(args.chapters or settings.index_chapters)
    except ValueError as exc:
        parser.error(str(exc))
    embedder = get_embedder(settings)
    store = ReportStore(settings.chroma_dir, embedder.name)
    try:
        with DartClient() as client:
            corp_code = _resolve_corp_code(args, client)
            if corp_code is None:
                return 2
            result = index_company_report(
                client,
                corp_code,
                store,
                embedder,
                chunk_size=settings.chunk_size,
                chunk_overlap=settings.chunk_overlap,
                include_financial_detail=args.include_financial_detail,
                chapters=chapters,
                dump_dir=settings.processed_dir,
                reindex=args.reindex,
            )
    except DartError as exc:
        logger.error("%s", exc)
        return 1

    ref = result.ref
    print(f"{ref.corp_name} ({ref.corp_code})  {ref.report_nm}  접수번호 {ref.rcept_no}")
    if result.skipped_refs:
        print(f"핵심 섹션이 없어 건너뛴 후보: {result.skipped_refs}")
    state = "기존 색인 사용" if result.reused else "색인 완료"
    print(f"{state}: 섹션 {result.n_sections}개, 청크 {result.n_chunks}개")
    print(f"섹션 트리 덤프: {result.dump_path}")

    retriever = ReportRetriever(store, embedder)
    if args.query:
        print(f"\n질문: {args.query}")
        _print_hits(
            retriever.retrieve(corp_code, args.query, args.k, args.section, rcept_no=ref.rcept_no)
        )
    else:
        print(f"\n샘플 검색: '{SAMPLE_QUERY}' 상위 {SAMPLE_COUNT}개")
        _print_hits(
            retriever.retrieve(corp_code, SAMPLE_QUERY, SAMPLE_COUNT, rcept_no=ref.rcept_no)
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
