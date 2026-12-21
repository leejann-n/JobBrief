"""임베딩 모델의 최대 입력 길이 때문에 잘리는 청크를 센다(E3 부록).

색인과 같은 파서·청커(캐시된 사업보고서 XML)로 청크를 만들고, 모델 토크나이저로
`embed_text`(문서 접두어 포함) 길이를 재서 한도를 넘는 청크를 회사별로 집계한다.
정답 섹션(relevant_sections)에 잘린 청크가 있는지도 질문별로 알려준다.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from pathlib import Path

from jobbrief.config import Settings
from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.eval.retrieval import Question, is_hit
from jobbrief.rag.chunker import chunk_sections
from jobbrief.rag.report_parser import parse_chapters, parse_report_file
from jobbrief.schemas.report import ReportRef

logger = logging.getLogger(__name__)

DOC_PREFIX = "passage: "  # e5 계열 문서 접두어(Embedder와 동일)


def _report_path(raw_dir: Path, rcept_no: str) -> Path:
    return raw_dir / "dart" / "reports" / rcept_no / f"{rcept_no}.xml"


def truncation_stats(
    questions: list[Question],
    settings: Settings,
    *,
    model: str,
    max_len: int,
    doc_prefix: str = DOC_PREFIX,
) -> SuiteResult:
    """회사별 잘린 청크 수·비율과, 정답 섹션에 잘린 청크가 있는 질문을 센다."""
    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(model)
    refs: dict[str, Question] = {q.rcept_no: q for q in questions}
    per_company: dict[str, dict[str, float]] = {}
    truncated_by_section: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    totals = [0, 0]
    for rcept_no, q in refs.items():
        path = _report_path(settings.raw_dir, rcept_no)
        sections = parse_report_file(path, chapters=parse_chapters(settings.index_chapters))
        ref = ReportRef(
            corp_code=q.corp_code,
            corp_name=q.corp_name,
            rcept_no=rcept_no,
            rcept_dt=rcept_no[:8],
            report_nm="사업보고서",
            bsns_year=int(rcept_no[:4]) - 1,
        )
        chunks = chunk_sections(
            sections, ref, size=settings.chunk_size, overlap=settings.chunk_overlap
        )
        lengths = [
            len(tokenizer(doc_prefix + c.embed_text, add_special_tokens=True)["input_ids"])
            for c in chunks
        ]
        over = [(c, n) for c, n in zip(chunks, lengths, strict=True) if n > max_len]
        for c, _ in over:
            truncated_by_section[rcept_no][" > ".join(c.section_path)] += 1
        per_company[q.corp_name] = {
            "청크 수": len(chunks),
            "잘린 청크": len(over),
            "비율": round(len(over) / len(chunks), 4) if chunks else 0.0,
            "최장(토큰)": max(lengths, default=0),
        }
        totals[0] += len(chunks)
        totals[1] += len(over)

    affected: list[dict] = []
    for q in questions:
        hit_sections = {
            sec: n
            for sec, n in truncated_by_section[q.rcept_no].items()
            if is_hit(sec, q.relevant_sections)
        }
        if hit_sections:
            affected.append(
                {
                    "id": q.id,
                    "relevant": " | ".join(q.relevant_sections),
                    "truncated_in_sections": hit_sections,
                }
            )
    return SuiteResult(
        suite="rag_truncation",
        run_date=today_str(),
        metrics={
            "max_len": max_len,
            "chunks_total": totals[0],
            "chunks_truncated": totals[1],
            "truncated_ratio": round(totals[1] / totals[0], 4) if totals[0] else 0.0,
            "questions_with_truncated_answer_chunk": len(affected),
            "questions_total": len(questions),
        },
        breakdown={"회사별": {k: v["비율"] for k, v in per_company.items()}},
        failures=affected,
        config={
            "model": model,
            "per_company": per_company,
            "chunk_size": settings.chunk_size,
            "chunk_overlap": settings.chunk_overlap,
        },
        notes=["청크는 캐시된 XML을 색인과 같은 청커로 다시 만들어 센 값(임베딩·DART 호출 없음)"],
    )
