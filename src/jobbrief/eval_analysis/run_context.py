"""평가 실행 조건 기록(Phase 14 사전 등록 A): 커밋 sha, 프롬프트 해시, 모델·effort, 색인 상태.

실행 결과 `config`에 넣어, 나중에 "어떤 코드·프롬프트·색인으로 돌렸는지"를 확인할 수 있게 한다.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import Any

import chromadb
from chromadb.config import Settings as ChromaSettings

from jobbrief.eval_analysis.redact import normalized_bytes
from jobbrief.rag.store import COLLECTION_NAME


def git_state(root: Path) -> dict[str, Any]:
    """HEAD 커밋 sha와, 추적 파일에 커밋되지 않은 변경이 있는지."""

    def run(*args: str) -> str:
        return subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    return {
        "commit": run("rev-parse", "HEAD"),
        "dirty": bool(run("status", "--porcelain", "--untracked-files=no")),
    }


def prompt_hashes(root: Path) -> dict[str, str]:
    """`prompts/` 아래 모든 .md 파일의 SHA-256(줄바꿈 LF 정규화 기준)."""
    base = root / "prompts"
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(normalized_bytes(p)).hexdigest()
        for p in sorted(base.rglob("*.md"))
    }


def index_state(chroma_dir: Path, corp_codes: list[str]) -> dict[str, Any]:
    """색인 상태(읽기 전용): 색인 모델명과 회사별 최신 접수번호·청크 수."""
    client = chromadb.PersistentClient(
        path=str(chroma_dir), settings=ChromaSettings(anonymized_telemetry=False)
    )
    col = client.get_or_create_collection(COLLECTION_NAME)
    out: dict[str, Any] = {"total_chunks": col.count(), "corps": {}}
    models: set[str] = set()
    for code in corp_codes:
        got = col.get(where={"corp_code": code}, include=["metadatas"])
        metas = got.get("metadatas") or []
        if not metas:
            out["corps"][code] = {"chunks": 0}
            continue
        models |= {str(m.get("embedding_model")) for m in metas}
        latest = max(metas, key=lambda m: (int(m["bsns_year"]), str(m["rcept_dt"])))
        out["corps"][code] = {
            "chunks": len(metas),
            "rcept_no": str(latest["rcept_no"]),
            "bsns_year": int(latest["bsns_year"]),
        }
    out["embedding_models"] = sorted(models)
    return out


def build_run_context(
    root: Path,
    *,
    model: str,
    chroma_dir: Path | None = None,
    corp_codes: list[str] | None = None,
    **efforts: str | None,
) -> dict[str, Any]:
    """실행 조건 한 묶음. `efforts`는 generator_effort·judge_effort 같은 이름=값.

    색인을 쓰지 않는 평가(E2·E6)는 `chroma_dir`를 생략한다(색인 상태 항목이 빠진다).
    """
    context: dict[str, Any] = {
        "git": git_state(root),
        "prompt_sha256": prompt_hashes(root),
        "model": model,
        **efforts,
    }
    if chroma_dir is not None:
        context["index"] = index_state(chroma_dir, corp_codes or [])
    return context
