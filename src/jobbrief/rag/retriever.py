"""사업보고서 검색: 질의 임베딩 → 최신 보고서에서 상위 k → 출처 붙은 청크."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from functools import lru_cache

from jobbrief.rag.dedup import DEFAULT_THRESHOLD as DEFAULT_DEDUP_THRESHOLD
from jobbrief.rag.dedup import dedup_chunks
from jobbrief.rag.embedder import Embedder, get_embedder
from jobbrief.rag.store import ReportStore
from jobbrief.schemas.report import RetrievedChunk

logger = logging.getLogger(__name__)

# 리스크 검색 쿼리. 문장형 질문에 "위험"이 들어가면 임베딩이 재무위험 청크(이자율·주가)로 쏠려서,
# 사업위험은 근거 섹션이 쓰는 명사형 표현("시장여건", "가격 변동 현황")으로 질의한다.
RISK_QUERIES = [
    # 사업위험: 수요·가격·경쟁·고객·원재료
    "시장 여건과 수요 전망",
    "제품 가격 변동 추이",
    "경쟁 상황과 시장 점유율",
    "주요 고객과 매출 집중도",
    "원재료 가격 변동과 조달처",
    # 규제·법적
    "법규상의 규제 및 인허가",
    "행정기관 제재",
    "소송 및 우발부채",
    # 재무위험
    "환율 이자율 등 시장위험 관리",
    "유동성 및 신용 위험",
]
# 사업 방향 검색 쿼리(신규 사업·투자·연구개발·성장 전략)
DIRECTION_QUERIES = [
    "신규 사업 추진 계획",
    "시설 투자 계획",
    "연구개발 활동 및 성과",
    "향후 성장 전략",
]
FILTER_OVERFETCH = 5  # section_filter 사용 시 k의 몇 배를 가져와 거를지
FILTER_MIN_FETCH = 30
DEDUP_OVERFETCH = 3  # 중복 제거로 줄어들 것에 대비해 k의 몇 배를 가져올지
DEDUP_MIN_EXTRA = 10


class ReportRetriever:
    """저장소와 임베더를 묶은 검색기."""

    def __init__(
        self,
        store: ReportStore,
        embedder: Embedder,
        dedup_threshold: float = DEFAULT_DEDUP_THRESHOLD,
    ) -> None:
        self.store = store
        self.embedder = embedder
        self.dedup_threshold = dedup_threshold  # 본문 겹침이 이 값 이상이면 중복(1 초과면 끔)

    def retrieve(
        self,
        corp_code: str,
        query: str,
        k: int = 5,
        section_filter: str | None = None,
        *,
        rcept_no: str | None = None,
    ) -> list[RetrievedChunk]:
        """회사의 사업보고서에서 질의와 가까운 청크 k개.

        - `rcept_no`가 없으면 색인된 보고서 중 가장 최신 것만 검색한다.
        - `section_filter`: 섹션 경로에 이 문자열이 포함된 청크만
          (예: "위험관리", "II. 사업의 내용").
        """
        target = rcept_no or self.store.latest_rcept_no(corp_code)
        if target is None:
            logger.warning("색인된 사업보고서가 없습니다: corp_code=%s", corp_code)
            return []
        vector = self.embedder.embed_query(query)
        total = self.store.count(target)
        fetch = k * (FILTER_OVERFETCH if section_filter else DEDUP_OVERFETCH)
        fetch = max(fetch, FILTER_MIN_FETCH if section_filter else k + DEDUP_MIN_EXTRA)
        while True:
            hits = self.store.query(vector, target, fetch)
            if section_filter:
                hits = [c for c in hits if section_filter in c.section_path]
            hits = dedup_chunks(hits, self.dedup_threshold)
            if len(hits) >= k or fetch >= total:
                return hits[:k]
            fetch = min(fetch * 3, total)

    def chunks_by_id(self, chunk_ids: Sequence[str]) -> dict[str, RetrievedChunk]:
        """청크 ID로 청크 전문을 읽는다(근거 검증 노드용, `ReportStore.chunks_by_id`와 같다)."""
        return self.store.chunks_by_id(chunk_ids)

    def retrieve_risks(
        self, corp_code: str, k_per_query: int = 3, *, rcept_no: str | None = None
    ) -> list[RetrievedChunk]:
        """리스크 질의를 모두 돌려 합친다. 본문이 거의 같은 청크는 점수 높은 것만 남긴다."""
        return self._retrieve_many(RISK_QUERIES, corp_code, k_per_query, rcept_no)

    def retrieve_direction(
        self, corp_code: str, k_per_query: int = 3, *, rcept_no: str | None = None
    ) -> list[RetrievedChunk]:
        """사업 방향(신규 사업·투자·연구개발·성장 전략) 질의를 모두 돌려 합친다."""
        return self._retrieve_many(DIRECTION_QUERIES, corp_code, k_per_query, rcept_no)

    def retrieve_overview(
        self, corp_code: str, k: int = 3, *, rcept_no: str | None = None
    ) -> list[RetrievedChunk]:
        """'II. 사업의 내용 > 1. 사업의 개요' 섹션에서 회사 소개 청크를 가져온다."""
        return self.retrieve(
            corp_code,
            "회사의 사업 개요와 주요 제품 및 서비스",
            k,
            section_filter="II. 사업의 내용 > 1. 사업의 개요",
            rcept_no=rcept_no,
        )

    def _retrieve_many(
        self, queries: list[str], corp_code: str, k_per_query: int, rcept_no: str | None
    ) -> list[RetrievedChunk]:
        merged: list[RetrievedChunk] = []
        for query in queries:
            merged.extend(self.retrieve(corp_code, query, k_per_query, rcept_no=rcept_no))
        return dedup_chunks(merged, self.dedup_threshold)


@lru_cache
def default_retriever() -> ReportRetriever:
    """설정(.env)에 따른 기본 검색기."""
    from jobbrief.config import get_settings

    settings = get_settings()
    embedder = get_embedder(settings)
    return ReportRetriever(ReportStore(settings.chroma_dir, embedder.name), embedder)


def retrieve(
    corp_code: str, query: str, k: int = 5, section_filter: str | None = None
) -> list[RetrievedChunk]:
    """기본 검색기로 검색한다."""
    return default_retriever().retrieve(corp_code, query, k, section_filter)


def retrieve_risks(corp_code: str) -> list[RetrievedChunk]:
    """기본 검색기로 리스크 관련 청크를 모아 온다."""
    return default_retriever().retrieve_risks(corp_code)
