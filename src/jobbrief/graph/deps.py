"""브리프 그래프가 쓰는 외부 의존성 묶음. 테스트에서는 가짜로 바꿔 끼운다."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from jobbrief.analysis.experience import ExperienceStore
from jobbrief.analysis.risk import ChunkRetriever
from jobbrief.data.dart.client import DartClient
from jobbrief.data.news.client import NaverNewsClient
from jobbrief.graph.state import EventCallback
from jobbrief.llm.client import LLMClient

logger = logging.getLogger(__name__)


def _read_conn() -> sqlite3.Connection:
    from jobbrief.db.connection import connect_readonly

    return connect_readonly()


@dataclass
class BriefDeps:
    """그래프 노드가 쓰는 의존성.

    `ensure_financials`/`ensure_index`가 None이면 on-demand 적재·색인을 건너뛴다(`--no-ingest`).
    """

    llm: LLMClient
    experience_store: ExperienceStore
    briefs_dir: Path
    news_client: NaverNewsClient | None = None
    dart_client: DartClient | None = None
    retriever: ChunkRetriever | None = None
    conn_factory: Callable[[], sqlite3.Connection] = (
        _read_conn  # 읽기 전용 DB 연결(노드마다 열고 닫음)
    )
    has_index: Callable[[str], bool] = lambda corp_code: True  # noqa: E731
    ensure_financials: Callable[[str], None] | None = None
    ensure_index: Callable[[str], None] | None = None
    on_event: EventCallback | None = None
    news_days: int | None = None
    now: Callable[[], datetime] = field(default=datetime.now)


def default_deps(
    llm: LLMClient, *, ingest: bool = True, on_event: EventCallback | None = None
) -> BriefDeps:
    """설정(.env)에 따른 실제 의존성. 네이버 키가 없으면 뉴스 클라이언트는 None."""
    from jobbrief.config import get_settings
    from jobbrief.data.dart.ingest import ingest_company
    from jobbrief.db.connection import connect
    from jobbrief.rag.indexer import index_company_report
    from jobbrief.rag.report_parser import parse_chapters
    from jobbrief.rag.retriever import default_retriever

    settings = get_settings()
    dart = DartClient()
    retriever = default_retriever()
    news = NaverNewsClient() if settings.naver_client_id and settings.naver_client_secret else None

    def has_index(corp_code: str) -> bool:
        return retriever.store.latest_rcept_no(corp_code) is not None

    def ensure_financials(corp_code: str) -> None:
        logger.info("재무 데이터를 DART에서 적재합니다: %s", corp_code)
        conn = connect()
        try:
            ingest_company(corp_code, client=dart, conn=conn)
        finally:
            conn.close()

    def ensure_index(corp_code: str) -> None:
        logger.info("사업보고서를 색인합니다(CPU 임베딩, 수 분 걸릴 수 있음): %s", corp_code)
        index_company_report(
            dart,
            corp_code,
            retriever.store,
            retriever.embedder,
            chunk_size=settings.chunk_size,
            chunk_overlap=settings.chunk_overlap,
            chapters=parse_chapters(settings.index_chapters),
        )

    return BriefDeps(
        llm=llm,
        experience_store=ExperienceStore(settings.user_dir / "experiences.json"),
        briefs_dir=settings.user_dir / "briefs",
        news_client=news,
        dart_client=dart,
        retriever=retriever,
        has_index=has_index,
        ensure_financials=ensure_financials if ingest else None,
        ensure_index=ensure_index if ingest else None,
        on_event=on_event,
    )
