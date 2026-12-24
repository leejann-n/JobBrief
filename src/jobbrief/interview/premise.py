"""예상 질문이 기록에 없는 사실을 전제하는지 보는 코드 검사(LLM 없음, 경고만).

사전 등록 규칙: `docs/EVALUATION.md` "Phase 15 사전 등록" J6. 뜻으로만 드러나는 전제(느낀 점,
갈등이 있었다는 가정 등)는 잡지 못한다.
"""

from __future__ import annotations

import json
import re

from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import InterviewQuestion
from jobbrief.schemas.posting import PostingAnalysis

PREMISE_NOTE_PREFIX = "경험 기록에서 확인되지 않는 전제가 있을 수 있는 질문"

_PREMISE_RE = re.compile(r"셨|하신 |했는데|었는데|았는데|였는데")
# 2자 이상의 영문 낱말 또는 숫자
_TERM_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#.\-]*[A-Za-z0-9+#]|\d+(?:[.,]\d+)*")


def has_premise_expression(text: str) -> bool:
    """지원자가 무언가를 했다고 전제하는 말투가 있는지."""
    return bool(_PREMISE_RE.search(text))


def _norm(text: str) -> str:
    return text.lower().replace(",", "")


def unverified_premise(
    question: InterviewQuestion, experiences: list[Experience], posting: PostingAnalysis
) -> bool:
    """(가) 전제 말투가 있는데 연결된 경험이 없거나, (나) 질문의 영문 낱말·숫자가 연결된
    경험(연결이 없으면 전체 경험)·공고·출처 제목 어디에도 없으면 True."""
    related = [e for e in experiences if e.id in question.related.experience_ids]
    if not related and has_premise_expression(question.question):
        return True
    records = [e.model_dump(mode="json", exclude={"id"}) for e in related or experiences]
    allowed = _norm(
        json.dumps(records, ensure_ascii=False)
        + posting.model_dump_json()
        + " ".join(c.title for c in question.related.citations)
    )
    return any(_norm(t) not in allowed for t in _TERM_RE.findall(question.question))
