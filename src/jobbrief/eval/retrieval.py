"""E3 사업보고서 검색 평가: 질문셋 로딩, Recall@k, MRR, 질의 지연.

- 질문셋(`rag_questions.jsonl`)은 사람이 검수한 문항(`reviewed: true`)만 채점한다.
- 정답 판정: 검색된 청크의 `section_path`에 `relevant_sections` 중 하나가 부분 일치하면 적중.
  `relevant_sections`는 "같은 답이 들어 있는 섹션 후보"이므로 하나만 맞아도 적중이다.
- Recall@k = 상위 k개 안에 적중 청크가 있는 문항의 비율, MRR = 첫 적중 순위의 역수 평균
  (k_max 안에서 못 찾으면 0). 순위는 중복 제거(dedup) 후 기준이다.
- 두 가지 점수를 함께 낸다. lenient(기본 이름 `recall_at_k`, `mrr`)는 `relevant_sections` 중
  하나라도 맞으면 적중, strict(`strict_*`)는 첫 번째(원래 정답) 섹션만 적중으로 본다. 검수에서
  추가한 대체 섹션이 점수를 부풀리는지 보려는 용도다.
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field, field_validator

from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.schemas.report import RetrievedChunk

TARGET_RECALL_AT_5 = 0.8  # docs/EVALUATION.md E3 목표
DEFAULT_KS = (1, 3, 5)
K_MAX = 10
FAIL_SHOW = 3  # 실패 사례에 보여줄 상위 청크 수


class Question(BaseModel):
    """RAG 질문셋 한 문항."""

    id: str
    corp_name: str
    corp_code: str
    rcept_no: str
    question: str
    relevant_sections: list[str] = Field(min_length=1)
    key_facts: list[str] = Field(default_factory=list)
    type: str = ""
    style: str = ""
    reviewed: bool = False
    review_method: str = ""  # 어떻게 검수했는지(결과 해석 때 한계를 알 수 있게)
    review_status: str = ""  # human_verified / human_partial / pending_human / auto_only
    draft_notes: str = ""
    review_notes: str = ""

    @field_validator("relevant_sections")
    @classmethod
    def _no_blank(cls, value: list[str]) -> list[str]:
        if any(not v.strip() for v in value):
            raise ValueError("relevant_sections에 빈 문자열이 있습니다")
        return value


class ChunkRetriever(Protocol):
    """검색기 인터페이스(`ReportRetriever` 또는 테스트용 가짜)."""

    def retrieve(
        self, corp_code: str, query: str, k: int = 5, *, rcept_no: str | None = None
    ) -> list[RetrievedChunk]:
        """질의와 가까운 청크 k개."""
        ...


def load_questions(path: Path) -> list[Question]:
    """JSONL 질문셋을 읽는다. 형식이 틀리거나 id가 겹치면 줄 번호와 함께 ValueError."""
    questions: list[Question] = []
    seen: set[str] = set()
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            q = Question.model_validate(json.loads(line))
        except ValueError as exc:
            raise ValueError(f"{path.name}:{line_no}: {exc}") from exc
        if q.id in seen:
            raise ValueError(f"{path.name}:{line_no}: id가 중복됩니다: {q.id}")
        seen.add(q.id)
        questions.append(q)
    return questions


def is_hit(section_path: str, relevant_sections: Sequence[str]) -> bool:
    """청크의 섹션 경로가 정답 섹션 중 하나를 포함하는지."""
    return any(rel in section_path for rel in relevant_sections)


def first_hit_rank(
    chunks: Sequence[RetrievedChunk], relevant_sections: Sequence[str]
) -> int | None:
    """첫 적중 청크의 순위(1부터). 없으면 None."""
    for rank, chunk in enumerate(chunks, start=1):
        if is_hit(chunk.section_path, relevant_sections):
            return rank
    return None


def _percentile(values: list[float], pct: float) -> float:
    """최근접 순위 방식 백분위수(값이 없으면 0)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered) - 1, round(pct / 100 * len(ordered)) - 1))]


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def evaluate_retrieval(
    questions: list[Question],
    retriever: ChunkRetriever,
    *,
    ks: Sequence[int] = DEFAULT_KS,
    k_max: int = K_MAX,
    config: dict | None = None,
) -> SuiteResult:
    """검수된 문항마다 검색해 Recall@k, MRR, 질의 지연을 계산한다."""
    scored = [q for q in questions if q.reviewed]
    # lenient: relevant_sections 중 하나라도 맞으면 적중 / strict: 첫 번째(원래 정답) 섹션만 적중
    ranks: dict[str, int | None] = {}
    strict_ranks: dict[str, int | None] = {}
    latencies_ms: list[float] = []
    failures: list[dict] = []
    for q in scored:
        started = time.perf_counter()
        chunks = retriever.retrieve(q.corp_code, q.question, k_max, rcept_no=q.rcept_no)
        latencies_ms.append((time.perf_counter() - started) * 1000)
        rank = first_hit_rank(chunks, q.relevant_sections)
        strict_rank = first_hit_rank(chunks, q.relevant_sections[:1])
        ranks[q.id] = rank
        strict_ranks[q.id] = strict_rank
        lenient_miss = rank is None or rank > max(ks)
        if lenient_miss or strict_rank is None or strict_rank > max(ks):
            failures.append(
                {
                    "id": q.id,
                    "kind": "lenient_miss" if lenient_miss else "strict_only_miss",
                    "question": q.question,
                    "relevant": " | ".join(q.relevant_sections),
                    "rank": rank,
                    "strict_rank": strict_rank,
                    "top": " || ".join(
                        f"{c.section_path} ({c.score:.2f})" for c in chunks[:FAIL_SHOW]
                    ),
                }
            )

    def recall(k: int, subset: list[Question], by: dict[str, int | None] = ranks) -> float:
        return _mean([1.0 if (by[q.id] or k + 1) <= k else 0.0 for q in subset])

    def reciprocal(q: Question, by: dict[str, int | None] = ranks) -> float:
        rank = by[q.id]
        return 1.0 / rank if rank else 0.0

    top_k = max(ks)
    metrics: dict[str, float | int | bool | None] = {
        f"recall_at_{k}": recall(k, scored) for k in ks
    }
    metrics["mrr"] = _mean([reciprocal(q) for q in scored])
    metrics.update({f"strict_recall_at_{k}": recall(k, scored, strict_ranks) for k in ks})
    metrics["strict_mrr"] = _mean([reciprocal(q, strict_ranks) for q in scored])
    metrics["target_recall_at_5"] = TARGET_RECALL_AT_5
    metrics["passed"] = bool(scored) and metrics.get("recall_at_5", 0.0) >= TARGET_RECALL_AT_5  # type: ignore[operator]
    metrics["strict_passed"] = (
        bool(scored) and metrics.get("strict_recall_at_5", 0.0) >= TARGET_RECALL_AT_5  # type: ignore[operator]
    )
    metrics["questions_scored"] = len(scored)
    metrics["questions_skipped_unreviewed"] = len(questions) - len(scored)
    metrics["query_latency_ms_p50"] = round(_percentile(latencies_ms, 50), 1)
    metrics["query_latency_ms_p95"] = round(_percentile(latencies_ms, 95), 1)

    breakdown: dict[str, dict[str, float]] = {}
    for title, key in (("회사별", "corp_name"), ("유형별", "type"), ("문체별", "style")):
        groups: dict[str, list[Question]] = defaultdict(list)
        for q in scored:
            groups[getattr(q, key) or "(없음)"].append(q)
        breakdown[f"{title} Recall@{top_k}"] = {
            name: recall(top_k, items) for name, items in groups.items()
        }
        breakdown[f"{title} Recall@{top_k} (strict)"] = {
            name: recall(top_k, items, strict_ranks) for name, items in groups.items()
        }
    notes = [] if scored else ["검수된(reviewed=true) 문항이 없어 채점하지 않았습니다"]
    return SuiteResult(
        suite="rag",
        run_date=today_str(),
        metrics=metrics,
        breakdown=breakdown,
        failures=failures,
        config=config or {},
        notes=notes,
    )
