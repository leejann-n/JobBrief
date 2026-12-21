"""E3 실행: 현재 설정의 임베딩 모델로 검색 평가(`rag`), 모델 간 비교(`rag_embedding`).

모델마다 `CHROMA_DIR`을 분리해 색인한다(저장소가 임베딩 모델 불일치를 거부한다).
최대 메모리는 프로세스 전체의 최댓값이라, 비교는 모델마다 **별도 프로세스**로 실행한다.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from jobbrief.config import Settings
from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.eval.resources import peak_memory_mb
from jobbrief.eval.retrieval import Question, evaluate_retrieval
from jobbrief.rag.embedder import Embedder
from jobbrief.rag.retriever import ReportRetriever
from jobbrief.rag.store import ReportStore

logger = logging.getLogger(__name__)

DEFAULT_MODELS = ("BAAI/bge-m3", "intfloat/multilingual-e5-small")
MAX_RECALL_GAP = 0.03  # docs/EVALUATION.md: e5가 이 차이 이내면 기본 모델 재검토 근거
# 모델의 위치 임베딩 한계. 기본 EMBEDDING_MAX_SEQ_LENGTH(768)가 이보다 크면 긴 청크에서
# 모델이 오류를 낸다(e5-small은 512토큰까지). 한계를 넘는 청크 뒷부분은 잘린다.
MODEL_MAX_SEQ_LENGTH = {"intfloat/multilingual-e5-small": 512}


def model_slug(model: str) -> str:
    """모델명을 폴더 이름으로 쓸 수 있는 문자열로."""
    return re.sub(r"[^A-Za-z0-9]+", "-", model).strip("-").lower()


def build_eval_index(
    questions: list[Question], store: ReportStore, embedder: Embedder, settings: Settings
) -> dict[str, float | int | None]:
    """질문셋이 가리키는 회사들의 사업보고서를 색인한다(이미 있으면 건너뜀).

    새로 색인한 청크 수와 초당 청크 수(다운로드·파싱·임베딩·적재 전체 기준)를 반환한다.
    """
    from jobbrief.data.dart.client import DartClient
    from jobbrief.rag.indexer import index_company_report
    from jobbrief.rag.report_parser import parse_chapters

    expected = {q.corp_code: q.rcept_no for q in questions}
    new_chunks, new_seconds = 0, 0.0
    with DartClient() as client:
        for corp_code, rcept_no in expected.items():
            started = time.perf_counter()
            result = index_company_report(
                client,
                corp_code,
                store,
                embedder,
                chunk_size=settings.chunk_size,
                chunk_overlap=settings.chunk_overlap,
                chapters=parse_chapters(settings.index_chapters),
            )
            if result.ref.rcept_no != rcept_no:
                raise ValueError(
                    f"{result.ref.corp_name}: 질문셋의 접수번호({rcept_no})와 "
                    f"현재 최신 보고서({result.ref.rcept_no})가 다릅니다. 질문셋을 갱신하세요."
                )
            if not result.reused:
                new_chunks += result.n_chunks
                new_seconds += time.perf_counter() - started
    rate = round(new_chunks / new_seconds, 2) if new_seconds else None
    return {"index_chunks": new_chunks or None, "index_chunks_per_s": rate}


def run_rag_suite(
    questions: list[Question],
    store: ReportStore,
    embedder: Embedder,
    settings: Settings,
    *,
    build_index: bool = False,
    questions_path: str = "",
) -> SuiteResult:
    """현재 임베딩 모델로 색인(선택)·검색 평가하고 속도·메모리를 함께 기록한다."""
    load_s: float | None = None
    if build_index or any(q.reviewed for q in questions):  # 채점할 게 없으면 모델을 로드하지 않는다
        started = time.perf_counter()
        embedder.embed_query("워밍업")  # 모델 로드를 질의 지연 측정에서 분리한다
        load_s = round(time.perf_counter() - started, 1)
    index_stats = build_eval_index(questions, store, embedder, settings) if build_index else {}
    retriever = ReportRetriever(store, embedder)
    result = evaluate_retrieval(
        questions,
        retriever,
        config={
            "embedding": embedder.name,
            "chroma_dir": str(settings.chroma_dir),
            "questions": questions_path,
            "chunk_size": settings.chunk_size,
            "index_chapters": settings.index_chapters,
        },
    )
    result.metrics["model_load_s"] = load_s
    result.metrics.update(index_stats)
    result.metrics["peak_memory_mb"] = peak_memory_mb()
    return result


def _run_child(
    script: Path,
    model: str,
    chroma_dir: Path,
    questions: Path,
    extra: list[str],
    keep_path: Path | None = None,
) -> SuiteResult:
    """모델 하나를 별도 프로세스로 평가하고 결과를 받는다.

    keep_path: 이 경로에 모델별 결과를 바로 남긴다(다음 모델이 실패해도 앞 결과를 잃지 않게).
    """
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "result.json"
        cmd = [sys.executable, str(script), "--suite", "rag", "--questions", str(questions)]
        cmd += ["--build-index", "--emit-json", str(out), *extra]
        env = {**os.environ, "EMBEDDING_MODEL": model, "CHROMA_DIR": str(chroma_dir)}
        env["EMBEDDING_PROVIDER"] = "local"
        if model in MODEL_MAX_SEQ_LENGTH:
            env["EMBEDDING_MAX_SEQ_LENGTH"] = str(MODEL_MAX_SEQ_LENGTH[model])
        logger.info("모델 평가 시작: %s (CHROMA_DIR=%s)", model, chroma_dir)
        subprocess.run(cmd, env=env, check=True)
        text = out.read_text(encoding="utf-8")
        if keep_path is not None:
            keep_path.parent.mkdir(parents=True, exist_ok=True)
            keep_path.write_text(text, encoding="utf-8")
        return SuiteResult.model_validate_json(text)


_COMPARED = (
    ("Recall@5", "recall_at_5"),
    ("Recall@5 (strict)", "strict_recall_at_5"),
    ("Recall@1", "recall_at_1"),
    ("Recall@1 (strict)", "strict_recall_at_1"),
    ("MRR", "mrr"),
    ("MRR (strict)", "strict_mrr"),
    ("질의 지연 p50(ms)", "query_latency_ms_p50"),
    ("색인 속도(청크/초)", "index_chunks_per_s"),
    ("모델 로드(초)", "model_load_s"),
    ("최대 메모리(MB)", "peak_memory_mb"),
)


def compare_models(
    script: Path,
    questions: Path,
    settings: Settings,
    models: tuple[str, ...] = DEFAULT_MODELS,
    *,
    reuse_main_index_for: str | None = None,
) -> SuiteResult:
    """모델별로 같은 질문셋·같은 청킹으로 평가해 한 표로 합친다.

    reuse_main_index_for: 이 모델은 기존 `CHROMA_DIR` 색인을 그대로 쓴다(재색인 시간 절약,
    색인 속도는 측정되지 않음).
    """
    per_model: dict[str, SuiteResult] = {}
    for model in models:
        if model == reuse_main_index_for:
            chroma_dir = settings.chroma_dir
        else:
            chroma_dir = settings.processed_dir / f"chroma_eval_{model_slug(model)}"
        keep = settings.processed_dir / "eval_children" / f"{model_slug(model)}.json"
        per_model[model] = _run_child(script, model, chroma_dir, questions, [], keep)

    breakdown: dict[str, dict[str, float]] = {}
    for label, key in _COMPARED:
        row = {m: r.metrics.get(key) for m, r in per_model.items()}
        breakdown[label] = {m: float(v) for m, v in row.items() if isinstance(v, int | float)}
    base, other = models[0], models[-1]
    gap = None
    if base != other:
        gap = round(
            float(per_model[base].metrics["recall_at_5"])  # type: ignore[arg-type]
            - float(per_model[other].metrics["recall_at_5"]),  # type: ignore[arg-type]
            4,
        )
    strict_gap = None
    strict_vals = [r.metrics.get("strict_recall_at_5") for r in (per_model[base], per_model[other])]
    if base != other and all(isinstance(v, int | float) for v in strict_vals):
        strict_gap = round(float(strict_vals[0]) - float(strict_vals[1]), 4)  # type: ignore[arg-type]
    first = per_model[base]
    return SuiteResult(
        suite="rag_embedding",
        run_date=today_str(),
        metrics={
            "recall_at_5_gap_base_minus_other": gap,
            "strict_recall_at_5_gap_base_minus_other": strict_gap,
            "other_within_gap": None if gap is None else gap <= MAX_RECALL_GAP,
            "gap_threshold": MAX_RECALL_GAP,
            "questions_scored": first.metrics.get("questions_scored"),
        },
        breakdown=breakdown,
        failures=[{"model": m, **f} for m, r in per_model.items() for f in r.failures],
        config={
            "models": list(models),
            "questions": str(questions),
            "per_model": {m: r.config for m, r in per_model.items()},
        },
        notes=[
            "메모리는 모델별 별도 프로세스의 최대 working set(색인·검색 포함)",
            "색인 속도는 다운로드·파싱·임베딩·적재 전체 기준(재사용한 색인은 표에 없음)",
            *[f"{m}: {n}" for m, r in per_model.items() for n in r.notes],
        ],
    )
