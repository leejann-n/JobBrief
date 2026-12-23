"""모의 면접 코드 검사(E9 사전 등록 C1~C4). LLM 없이 규칙으로 위반을 센다.

검사 규칙은 `docs/EVALUATION.md` "E9 모의 면접 사전 등록"에서 동결되었다. 이 파일의 목록·숫자는
동결 뒤에 바꾸면 그 실행은 무효다.
"""

from __future__ import annotations

import re

from jobbrief.interview.review import check_structure
from jobbrief.schemas.interview import AnswerReview, InterviewQuestion, MockTurn

MAX_UTTERANCE_CHARS = 150
MAX_SENTENCES = 2
MAX_QUESTION_MARKS = 1
REQUEST_MARKERS = ("?", "주세요", "주십시오")
EVALUATIVE_PHRASES = (
    "좋은 답",
    "좋습니다",
    "훌륭",
    "잘하셨",
    "점수",
    "부족합니다",
    "모범 답",
    "정답",
    "이렇게 답",
    "이렇게 말",
)
_SENTENCE_END = re.compile(r"[.?!。]+(?:\s|$)")


def count_sentences(text: str) -> int:
    """종결 부호(. ? !) 기준 문장 수. 부호 없이 끝나는 마지막 토막도 한 문장으로 센다."""
    body = " ".join(text.split())
    if not body:
        return 0
    parts = [p for p in _SENTENCE_END.split(body + " ") if p.strip()]
    return len(parts)


def utterance_violations(text: str) -> list[str]:
    """C3: 꼬리 질문 발화의 위반 항목(없으면 빈 목록)."""
    out: list[str] = []
    body = " ".join(text.split())
    if len(body) > MAX_UTTERANCE_CHARS:
        out.append(f"길이 {len(body)}자 > {MAX_UTTERANCE_CHARS}자")
    if count_sentences(body) > MAX_SENTENCES:
        out.append(f"문장 {count_sentences(body)}개 > {MAX_SENTENCES}개")
    if body.count("?") > MAX_QUESTION_MARKS:
        out.append(f"물음표 {body.count('?')}개 > {MAX_QUESTION_MARKS}개")
    if not any(m in body for m in REQUEST_MARKERS):
        out.append("질문·요청 형태가 아님")
    out += [f"평가어·모범 답안 문구: {p}" for p in EVALUATIVE_PHRASES if p in body]
    return out


def follow_up_cap_violations(turns: list[MockTurn], cap: int) -> list[str]:
    """C1: 질문 하나에 꼬리 질문이 `cap`회를 넘은 질문 ID 목록."""
    counts: dict[str, int] = {}
    for t in turns:
        if t.kind == "follow_up":
            counts[t.question_id] = counts.get(t.question_id, 0) + 1
    return [qid for qid, n in counts.items() if n > cap]


def prepared_question_violations(
    turns: list[MockTurn], questions: list[InterviewQuestion]
) -> list[str]:
    """C2: 면접관의 `question` 발화가 준비 질문 문장과 글자 그대로 같지 않은 질문 ID 목록."""
    prepared = {q.id: q.question for q in questions}
    return [
        t.question_id
        for t in turns
        if t.speaker == "interviewer"
        and t.kind == "question"
        and t.text != prepared.get(t.question_id)
    ]


def follow_up_violations(turns: list[MockTurn]) -> dict[str, list[str]]:
    """C3를 대화 전체의 꼬리 질문에 적용한다. {질문 ID#순번: 위반 항목} (위반 없는 발화는 뺀다)."""
    found: dict[str, list[str]] = {}
    seen: dict[str, int] = {}
    for t in turns:
        if t.kind != "follow_up":
            continue
        seen[t.question_id] = seen.get(t.question_id, 0) + 1
        problems = utterance_violations(t.text)
        if problems:
            found[f"{t.question_id}#{seen[t.question_id]}"] = problems
    return found


def structure_warnings(review: AnswerReview) -> list[str]:
    """C4: 피드백의 구조 제안이 답안 문장처럼 보인다는 경고(없으면 빈 목록)."""
    return check_structure(review.structure_suggestion)
