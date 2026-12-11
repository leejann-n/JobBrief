"""예상 면접 질문 생성: LLM이 만든 질문을 코드가 검증·보정한다.

코드가 보장하는 것: 출처(Citation) 변환과 없는 ref·경험 ID 제거, 회사 이슈 질문의 인용 필수,
gap_probe는 갭 분석의 partial/none 역량만 대상, 카테고리별 개수(부족분 1회 재요청, 초과분 절단),
유사 질문 제거.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable

from pydantic import BaseModel, Field

from jobbrief.documents.context import build_brief_summary, experiences_json
from jobbrief.llm.client import LLMClient
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.brief import GapItem, JobBrief
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import (
    CATEGORIES,
    CATEGORY_LABELS,
    Difficulty,
    InterviewCategory,
    InterviewQuestion,
    InterviewRelated,
    QuestionSet,
)

logger = logging.getLogger(__name__)

QUESTION_MAX_TOKENS = 8192
MAX_PER_GAP = 2  # 갭 한 개당 gap_probe 질문 상한
SIMILARITY_THRESHOLD = 0.5  # 문자 2-gram 자카드 유사도가 이 값 이상이면 중복 질문
_NON_WORD_RE = re.compile(r"[\W_]+")


class QuestionGenerationError(Exception):
    """질문을 하나도 만들지 못했을 때."""


class _RawRelated(BaseModel):
    experience_ids: list[str] = Field(default_factory=list)
    source_refs: list[str] = Field(default_factory=list)
    essay_question_ids: list[str] = Field(default_factory=list)


class _RawQuestion(BaseModel):
    category: InterviewCategory
    question: str
    intent: str = ""
    good_answer_points: list[str] = Field(default_factory=list)
    related: _RawRelated = Field(default_factory=_RawRelated)
    difficulty: Difficulty = "medium"


class _Response(BaseModel):
    questions: list[_RawQuestion]


def question_similarity(a: str, b: str) -> float:
    """두 질문의 문자 2-gram 자카드 유사도(0~1). 공백·문장부호는 무시한다."""

    def grams(text: str) -> set[str]:
        s = _NON_WORD_RE.sub("", text.lower())
        return {s[i : i + 2] for i in range(len(s) - 1)} or ({s} if s else set())

    ga, gb = grams(a), grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


def collect_sources(brief: JobBrief) -> dict[str, Citation]:
    """브리프의 뉴스·리스크·사업 방향 인용을 ref 기준으로 모은다(같은 ref는 처음 것)."""
    sources: dict[str, Citation] = {}
    groups = [
        *(t.citations for t in brief.news.topics),
        *(r.citations for r in brief.risks),
        *(r.citations for r in brief.business_direction),
    ]
    for citations in groups:
        for c in citations:
            sources.setdefault(c.ref, c)
    return sources


def gap_probe_targets(brief: JobBrief) -> list[GapItem]:
    """면접관이 찌를 만한 약점: 갭 분석에서 partial/none인 역량."""
    return [g for g in brief.gaps if g.strength in ("partial", "none")]


def target_counts(n: int, has_sources: bool, gaps: list[GapItem]) -> dict[str, int]:
    """카테고리별 목표 개수. 출처가 없으면 회사 이슈 0, 약점이 없으면 gap_probe 0."""
    return {
        "job": n,
        "behavioral": n,
        "company_issue": n if has_sources else 0,
        "essay_based": n,
        "gap_probe": min(n, MAX_PER_GAP * len(gaps)),
    }


def _gaps_json(gaps: list[GapItem]) -> str:
    return json.dumps(
        [
            {
                "requirement": g.requirement,
                "strength": g.strength,
                "reasoning": g.reasoning,
                "suggestion": g.suggestion,
            }
            for g in gaps
        ],
        ensure_ascii=False,
    )


def _essays_json(brief: JobBrief, essays: dict[str, str] | None) -> str:
    if not essays:
        return "(자소서 없음 — essay_based는 이력서 경험 기반으로)"
    texts = {q.id: q.text for q in brief.posting.essay_questions}
    return json.dumps(
        [
            {"question_id": k, "question_text": texts.get(k, ""), "draft": v}
            for k, v in essays.items()
        ],
        ensure_ascii=False,
    )


def _targets_note(targets: dict[str, int]) -> str:
    counts = ", ".join(f"{c} {targets[c]}개" for c in CATEGORIES)
    return (
        "\n\n[추가 지시] 카테고리별 질문 수는 정확히 다음과 같습니다"
        f"(0개면 만들지 않습니다): {counts}.\n"
        f"gap_probe는 gaps의 한 역량당 최대 {MAX_PER_GAP}개까지입니다. "
        "company_issue의 related.source_refs에는 sources에 있는 ref를 최소 1개 넣으세요. "
        "sources에 뉴스 기사(ref가 http로 시작)가 있으면 company_issue 중 최소 1개는 "
        "뉴스 기사를 근거로 하고, 이 직무와 연결되는 뉴스를 우선하세요."
    )


def _news_note(existing: list[InterviewQuestion]) -> str:
    listed = "\n".join(f"- {q.question}" for q in existing)
    return (
        "\n\n[추가 지시] 이전 응답의 company_issue 질문에 뉴스 기사 출처가 하나도 없었습니다. "
        "company_issue 질문 1개만 새로 만드세요. related.source_refs에 sources의 뉴스 기사 ref"
        "(http로 시작)를 넣고, 이 직무와 연결되는 뉴스를 우선하세요. "
        f"아래 이미 만든 질문과 겹치지 않아야 합니다.\n{listed}"
    )


def _is_news_issue(q: InterviewQuestion) -> bool:
    return q.category == "company_issue" and any(
        c.source_type == "news" for c in q.related.citations
    )


def _retry_note(missing: dict[str, int], existing: list[InterviewQuestion]) -> str:
    need = ", ".join(f"{c} {n}개" for c, n in missing.items())
    listed = "\n".join(f"- {q.question}" for q in existing)
    return (
        f"\n\n[추가 지시] 이전 응답은 다음 카테고리의 질문이 부족했습니다: {need}. "
        "부족한 카테고리의 질문만, 부족한 개수만큼 새로 만드세요. "
        f"아래 이미 만든 질문과 겹치지 않아야 합니다.\n{listed}"
    )


class _Context:
    """한 번의 생성에서 쓰는 검증용 정보."""

    def __init__(
        self,
        sources: dict[str, Citation],
        exp_ids: set[str],
        essay_ids: set[str],
        targets: dict[str, int],
    ) -> None:
        self.sources, self.exp_ids, self.essay_ids, self.targets = (
            sources,
            exp_ids,
            essay_ids,
            targets,
        )
        self.news_only = False  # True면 뉴스 인용이 있는 company_issue 질문만 받는다


def _resolve_related(raw: _RawRelated, ctx: _Context) -> InterviewRelated:
    """존재하지 않는 경험 ID·ref·문항 ID는 버리고 ref는 Citation으로 바꾼다."""
    citations: list[Citation] = []
    for ref in raw.source_refs:
        found = ctx.sources.get(ref.strip().strip("[]").strip())
        if found is not None and found not in citations:
            citations.append(found)
        elif found is None:
            logger.warning("브리프에 없는 출처 ref를 버립니다: %r", ref)
    return InterviewRelated(
        experience_ids=[e for e in raw.experience_ids if e in ctx.exp_ids],
        citations=citations,
        essay_question_ids=[q for q in raw.essay_question_ids if q in ctx.essay_ids],
    )


def _absorb(
    raws: list[_RawQuestion], kept: list[InterviewQuestion], ctx: _Context, notes: list[str]
) -> None:
    """검증을 통과한 질문만 `kept`에 더한다(카테고리 상한·인용·중복 검사)."""
    for raw in raws:
        text = raw.question.strip()
        count = sum(1 for q in kept if q.category == raw.category)
        if not text or count >= ctx.targets.get(raw.category, 0):
            continue
        related = _resolve_related(raw.related, ctx)
        if raw.category == "company_issue" and not related.citations:
            notes.append(f"출처가 없는 회사 이슈 질문을 제거했습니다: {text[:30]}…")
            continue
        if ctx.news_only and not (
            raw.category == "company_issue"
            and any(c.source_type == "news" for c in related.citations)
        ):
            continue
        if any(question_similarity(text, q.question) >= SIMILARITY_THRESHOLD for q in kept):
            notes.append(f"비슷한 질문을 제거했습니다: {text[:30]}…")
            continue
        kept.append(
            InterviewQuestion(
                id="",
                category=raw.category,
                question=text,
                intent=raw.intent.strip(),
                good_answer_points=[p.strip() for p in raw.good_answer_points if p.strip()],
                related=related,
                difficulty=raw.difficulty,
            )
        )


def _shortfall(kept: list[InterviewQuestion], targets: dict[str, int]) -> dict[str, int]:
    have = {c: sum(1 for q in kept if q.category == c) for c in CATEGORIES}
    return {c: targets[c] - have[c] for c in CATEGORIES if targets[c] > have[c]}


def _ensure_news_issue(
    kept: list[InterviewQuestion],
    ctx: _Context,
    notes: list[str],
    ask: Callable[[str], None],
) -> None:
    """뉴스 출처가 있는데 뉴스 근거 회사 이슈 질문이 하나도 없으면 1회 보강한다.

    상한(목표 개수)에 찬 경우 마지막 회사 이슈 질문 1개를 빼고 그 자리에 받는다.
    보강에 실패하면 뺐던 질문을 되돌리고 안내한다.
    """
    has_news_source = any(c.source_type == "news" for c in ctx.sources.values())
    if not has_news_source or ctx.targets["company_issue"] == 0:
        return
    if any(_is_news_issue(q) for q in kept):
        return
    issues = [q for q in kept if q.category == "company_issue"]
    if not issues:  # 회사 이슈 질문 자체가 없으면 부족분 재요청이 이미 시도한 상태
        return
    dropped = issues[-1] if len(issues) >= ctx.targets["company_issue"] and issues else None
    if dropped is not None:
        kept.remove(dropped)
    logger.warning("뉴스 근거 회사 이슈 질문이 없어 1회 보강합니다")
    ctx.news_only = True
    try:
        ask(_news_note(kept))
    finally:
        ctx.news_only = False
    if any(_is_news_issue(q) for q in kept):
        return
    if dropped is not None:
        kept.append(dropped)
    notes.append("뉴스 기사를 근거로 한 회사 이슈 질문을 만들지 못했습니다.")


def generate_questions(
    brief: JobBrief,
    experiences: list[Experience],
    essays: dict[str, str] | None = None,
    n_per_category: int = 3,
    *,
    llm: LLMClient,
) -> QuestionSet:
    """예상 면접 질문을 만든다(LLM 1회, 카테고리가 모자라면 +1).

    `essays`는 {자소서 문항 ID: 초안 텍스트}. 질문 ID는 코드가 `iq-01`부터 카테고리 순으로 매긴다.
    재요청 후에도 모자란 카테고리는 `notes`에 안내하고, 하나도 못 만들면 예외를 낸다.
    """
    sources = collect_sources(brief)
    gaps = gap_probe_targets(brief)
    targets = target_counts(n_per_category, bool(sources), gaps)
    ctx = _Context(sources, {e.id for e in experiences}, set(essays or {}), targets)
    summary, _ = build_brief_summary(brief)
    prompt = load_prompt(
        "interview/question_generator.md",
        n_per_category=n_per_category,
        company_name=brief.posting.company_name,
        job_title=brief.posting.job_title,
        brief_summary=summary,
        sources_list="\n".join(f"[{c.ref}] {c.title}" for c in sources.values()) or "(없음)",
        gaps_json=_gaps_json(gaps),
        experiences_json=experiences_json(experiences),
        essays_json=_essays_json(brief, essays),
    )
    notes: list[str] = []
    kept: list[InterviewQuestion] = []

    def ask(extra: str) -> None:
        response = llm.complete_json(
            prompt.system, prompt.user + extra, _Response, max_tokens=QUESTION_MAX_TOKENS
        )
        _absorb(response.questions, kept, ctx, notes)

    ask(_targets_note(targets))
    missing = _shortfall(kept, targets)
    if missing:
        logger.warning("질문이 부족한 카테고리를 다시 요청합니다: %s", missing)
        ask(_targets_note(targets) + _retry_note(missing, kept))
        missing = _shortfall(kept, targets)
    _ensure_news_issue(kept, ctx, notes, ask)
    missing = _shortfall(kept, targets)
    for cat, n in missing.items():
        notes.append(f"{CATEGORY_LABELS[cat]} 질문을 {n}개 덜 만들었습니다.")
    for cat in CATEGORIES:
        if targets[cat] == 0:
            reason = (
                "출처가 되는 뉴스·리스크가 없어" if cat == "company_issue" else "보완할 약점이 없어"
            )
            if cat in ("company_issue", "gap_probe"):
                notes.append(f"{CATEGORY_LABELS[cat]} 질문은 {reason} 만들지 않았습니다.")
    if not kept:
        raise QuestionGenerationError("면접 질문을 하나도 만들지 못했습니다")

    ordered = sorted(kept, key=lambda q: CATEGORIES.index(q.category))
    questions = [q.model_copy(update={"id": f"iq-{i:02d}"}) for i, q in enumerate(ordered, 1)]
    for note in notes:
        logger.warning("%s", note)
    return QuestionSet(questions=questions, notes=notes)
