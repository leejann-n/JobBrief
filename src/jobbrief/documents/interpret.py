"""문항 해석: 문항마다 출제 의도·평가 역량·함정·연결할 회사 이슈를 정리한다."""

from __future__ import annotations

import json
import logging
import re

from pydantic import BaseModel

from jobbrief.documents.context import build_brief_summary, questions_json
from jobbrief.llm.client import LLMClient
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.documents import QuestionInterpretation
from jobbrief.schemas.posting import EssayQuestion

logger = logging.getLogger(__name__)

INTERPRET_MAX_TOKENS = 8192
_LABEL_PREFIX_RE = re.compile(r"^(?:뉴스|리스크|사업 방향)\s*:\s*")
RETRY_NOTE = (
    "\n\n[추가 지시] 이전 응답에서 위 questions의 일부 문항이 빠졌습니다. "
    "위 questions에 있는 문항만 해석하세요."
)


class NoQuestionsError(Exception):
    """공고에도 인자에도 자소서 문항이 없을 때."""


class InterpretationIncompleteError(Exception):
    """재요청 후에도 일부 문항이 해석되지 않았을 때."""


class _Response(BaseModel):
    interpretations: list[QuestionInterpretation]


def resolve_questions(
    brief: JobBrief, questions: list[EssayQuestion] | None
) -> list[EssayQuestion]:
    """인자로 받은 문항이 있으면 그것을, 없으면 공고의 문항을 쓴다. 둘 다 없으면 예외."""
    chosen = questions or brief.posting.essay_questions
    if not chosen:
        raise NoQuestionsError(
            "공고에 자소서 문항이 없습니다. 문항을 직접 입력해 questions 인자로 전달하세요."
        )
    ids = [q.id for q in chosen]
    if len(set(ids)) != len(ids):
        raise ValueError(f"문항 ID가 중복됩니다: {ids}")
    return chosen


def _ask(
    llm: LLMClient, brief: JobBrief, questions: list[EssayQuestion], summary: str, *, retry: bool
) -> _Response:
    p = brief.posting
    requirements = [
        {"name": r.name, "required": r.required, "evidence_text": r.evidence_text}
        for r in p.requirements
    ]
    prompt = load_prompt(
        "documents/question_interpreter.md",
        company_name=p.company_name,
        job_title=p.job_title,
        questions_json=questions_json(questions),
        requirements_json=json.dumps(requirements, ensure_ascii=False),
        company_brief_summary=summary,
    )
    user = prompt.user + (RETRY_NOTE if retry else "")
    return llm.complete_json(prompt.system, user, _Response, max_tokens=INTERPRET_MAX_TOKENS)


def _clean(raw: QuestionInterpretation, titles: set[str]) -> QuestionInterpretation:
    """브리프에 없는 출처 제목의 회사 연결 포인트를 제거한다(근거 없는 주장 금지)."""
    kept = []
    for hook in raw.company_hooks:
        # 요약의 "[뉴스: 제목]" 라벨을 따라 "뉴스: 제목"으로 적는 경우가 있어 접두어를 뗀다
        title = _LABEL_PREFIX_RE.sub("", hook.source_title.strip())
        if title in titles and hook.hook.strip():
            kept.append(hook.model_copy(update={"source_title": title}))
        else:
            logger.warning("브리프에 없는 출처의 회사 연결 포인트를 제거: %r", hook.source_title)
    return raw.model_copy(update={"company_hooks": kept})


def interpret_questions(
    brief: JobBrief,
    *,
    llm: LLMClient,
    questions: list[EssayQuestion] | None = None,
) -> list[QuestionInterpretation]:
    """문항별 해석을 만든다(LLM 1회, 누락 시 +1). 문항 순서는 입력 순서를 따른다.

    공고에 문항이 없으면 `questions`로 직접 받는다. 재요청 후에도 빠진 문항이 있으면
    `InterpretationIncompleteError`.
    """
    resolved = resolve_questions(brief, questions)
    summary, titles = build_brief_summary(brief)
    wanted = {q.id for q in resolved}
    found: dict[str, QuestionInterpretation] = {}

    def absorb(response: _Response) -> None:
        for raw in response.interpretations:
            if raw.question_id not in wanted:
                logger.warning("입력에 없는 문항 해석을 버립니다: %r", raw.question_id)
            elif raw.question_id not in found:
                found[raw.question_id] = _clean(raw, titles)

    absorb(_ask(llm, brief, resolved, summary, retry=False))
    missing = [q for q in resolved if q.id not in found]
    if missing:
        logger.warning(
            "해석이 빠진 문항 %d개를 다시 요청합니다: %s", len(missing), [q.id for q in missing]
        )
        absorb(_ask(llm, brief, missing, summary, retry=True))
        missing = [q for q in resolved if q.id not in found]
    if missing:
        raise InterpretationIncompleteError(f"해석되지 않은 문항: {[q.id for q in missing]}")
    return [found[q.id] for q in resolved]
