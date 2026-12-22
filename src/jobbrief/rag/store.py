"""ChromaDB 영속 저장소: 컬렉션 `business_reports`."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import chromadb
from chromadb.config import Settings as ChromaSettings

from jobbrief.schemas.report import PATH_SEP, Chunk, ReportRef, RetrievedChunk

logger = logging.getLogger(__name__)

COLLECTION_NAME = "business_reports"
ADD_BATCH = 256


class EmbeddingMismatchError(RuntimeError):
    """저장된 벡터와 다른 임베딩 모델로 접근했다(섞으면 검색이 무의미해진다)."""


def _and(*conds: dict[str, Any]) -> dict[str, Any]:
    return conds[0] if len(conds) == 1 else {"$and": list(conds)}


class ReportStore:
    """사업보고서 청크 저장소.

    메타데이터: corp_code, corp_name, rcept_no, bsns_year, section_path, chunk_id
    (+ rcept_dt, subheading, embedding_model).
    """

    def __init__(self, path: Path, embedding_name: str) -> None:
        path.mkdir(parents=True, exist_ok=True)
        client = chromadb.PersistentClient(
            path=str(path), settings=ChromaSettings(anonymized_telemetry=False)
        )
        self._col = client.get_or_create_collection(
            COLLECTION_NAME, metadata={"hnsw:space": "cosine"}
        )
        self.embedding_name = embedding_name

    def _check_model(self) -> None:
        got = self._col.get(limit=1, include=["metadatas"])
        metas = got.get("metadatas") or []
        if metas and metas[0].get("embedding_model") != self.embedding_name:
            raise EmbeddingMismatchError(
                f"이 저장소는 '{metas[0].get('embedding_model')}'로 색인되어 있어 "
                f"'{self.embedding_name}'로는 쓸 수 없습니다. "
                "CHROMA_DIR을 분리하거나 폴더를 지우고 다시 색인하세요."
            )

    def has_report(self, rcept_no: str) -> bool:
        """해당 접수번호 청크가 이미 색인되어 있는지."""
        got = self._col.get(where={"rcept_no": rcept_no}, limit=1)
        return bool(got["ids"])

    def count(self, rcept_no: str | None = None) -> int:
        """청크 수(접수번호 지정 시 그 보고서만)."""
        if rcept_no is None:
            return self._col.count()
        return len(self._col.get(where={"rcept_no": rcept_no}, include=[])["ids"])

    def all_documents(self, corp_codes: Sequence[str] | None = None) -> list[str]:
        """저장된 청크 본문 전부(회사 지정 시 그 회사들만). 공개 전 발췌 검사용 읽기 전용 조회."""
        if corp_codes is None:
            got = self._col.get(include=["documents"])
        else:
            got = self._col.get(
                where={"corp_code": {"$in": list(corp_codes)}}, include=["documents"]
            )
        return [d for d in (got.get("documents") or []) if d]

    def chunks_by_id(self, chunk_ids: Sequence[str]) -> dict[str, RetrievedChunk]:
        """청크 ID로 청크(본문 포함)를 읽는다(읽기 전용). 없는 ID는 결과에 없다. score는 0.

        저장해 둔 생성 결과를 다시 채점할 때, 생성 당시 LLM에 준 청크 전문을 복원하는 데 쓴다.
        """
        ids = list(dict.fromkeys(chunk_ids))
        if not ids:
            return {}
        got = self._col.get(where={"chunk_id": {"$in": ids}}, include=["documents", "metadatas"])
        out: dict[str, RetrievedChunk] = {}
        for doc, meta in zip(got["documents"] or [], got["metadatas"] or [], strict=True):
            chunk_id = str(meta["chunk_id"])
            out[chunk_id] = RetrievedChunk(
                chunk_id=chunk_id,
                text=doc,
                corp_code=str(meta["corp_code"]),
                corp_name=str(meta["corp_name"]),
                rcept_no=str(meta["rcept_no"]),
                rcept_dt=str(meta["rcept_dt"]),
                bsns_year=int(meta["bsns_year"]),
                section_path=str(meta["section_path"]),
                subheading=str(meta["subheading"]) or None,
                score=0.0,
            )
        return out

    def replace_report(
        self, ref: ReportRef, chunks: Sequence[Chunk], vectors: Sequence[Sequence[float]]
    ) -> int:
        """같은 접수번호의 기존 청크를 지우고 새로 적재한다. 적재한 청크 수를 반환."""
        if len(chunks) != len(vectors):
            raise ValueError("청크 수와 벡터 수가 다릅니다")
        self._check_model()
        self._col.delete(where={"rcept_no": ref.rcept_no})
        for start in range(0, len(chunks), ADD_BATCH):
            part = chunks[start : start + ADD_BATCH]
            self._col.add(
                ids=[c.chunk_id for c in part],
                documents=[c.text for c in part],
                embeddings=[list(v) for v in vectors[start : start + ADD_BATCH]],
                metadatas=[
                    {
                        "corp_code": ref.corp_code,
                        "corp_name": ref.corp_name,
                        "rcept_no": ref.rcept_no,
                        "rcept_dt": ref.rcept_dt,
                        "bsns_year": ref.bsns_year,
                        "section_path": PATH_SEP.join(c.section_path),
                        "subheading": c.subheading or "",
                        "chunk_id": c.chunk_id,
                        "embedding_model": self.embedding_name,
                    }
                    for c in part
                ],
            )
        logger.info("Chroma 적재 완료: %s, %d청크", ref.rcept_no, len(chunks))
        return len(chunks)

    def latest_rcept_no(self, corp_code: str) -> str | None:
        """회사의 색인된 보고서 중 사업연도·접수일이 가장 최근인 접수번호."""
        got = self._col.get(where={"corp_code": corp_code}, include=["metadatas"])
        metas = got.get("metadatas") or []
        if not metas:
            return None
        best = max(
            metas, key=lambda m: (int(m["bsns_year"]), str(m["rcept_dt"]), str(m["rcept_no"]))
        )
        return str(best["rcept_no"])

    def query(self, vector: Sequence[float], rcept_no: str, n: int) -> list[RetrievedChunk]:
        """한 보고서 안에서 벡터와 가까운 청크 n개."""
        self._check_model()
        total = self.count(rcept_no)
        if total == 0:
            return []
        res = self._col.query(
            query_embeddings=[list(vector)],
            n_results=min(n, total),
            where={"rcept_no": rcept_no},
            include=["documents", "metadatas", "distances"],
        )
        out: list[RetrievedChunk] = []
        for doc, meta, dist in zip(
            res["documents"][0], res["metadatas"][0], res["distances"][0], strict=True
        ):
            out.append(
                RetrievedChunk(
                    chunk_id=str(meta["chunk_id"]),
                    text=doc,
                    corp_code=str(meta["corp_code"]),
                    corp_name=str(meta["corp_name"]),
                    rcept_no=str(meta["rcept_no"]),
                    rcept_dt=str(meta["rcept_dt"]),
                    bsns_year=int(meta["bsns_year"]),
                    section_path=str(meta["section_path"]),
                    subheading=str(meta["subheading"]) or None,
                    score=round(1.0 - float(dist), 4),
                )
            )
        return out
