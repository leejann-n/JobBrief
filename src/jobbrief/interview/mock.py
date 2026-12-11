"""(P2) 모의 면접: 질문 → 답변 → 꼬리 질문(최대 2회) → 다음 질문. 최소 구현.

대화 루프(CLI/UI)는 아직 없다. `MockSession`을 직접 호출해 진행한다.
다음 준비 질문은 LLM이 바꾸지 않고 준비된 문장 그대로 쓴다. 꼬리 질문 횟수 상한도 코드가 지킨다.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from typing import Literal

from pydantic import BaseModel

from jobbrief.interview.review import review_answer
from jobbrief.llm.client import LLMClient
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import (
    AnswerReview,
    InterviewQuestion,
    MockSummary,
    MockTurn,
)

logger = logging.getLogger(__name__)

MAX_FOLLOW_UPS = 2
MOCK_MAX_TOKENS = 2048
AXES = ("answers_question", "specificity", "company_link", "delivery")


class _Move(BaseModel):
    action: Literal["follow_up", "next_question", "end"]
    utterance: str = ""
    target_weakness: str = ""


class MockSession:
    """모의 면접 한 판. `start()` 후 `answer()`를 부르며 면접관 발화를 받는다."""

    def __init__(
        self,
        brief: JobBrief,
        questions: list[InterviewQuestion],
        *,
        llm: LLMClient,
        max_follow_ups: int = MAX_FOLLOW_UPS,
    ) -> None:
        if not questions:
            raise ValueError("모의 면접에 쓸 질문이 없습니다")
        self.brief, self.questions, self.llm = brief, questions, llm
        self.max_follow_ups = max_follow_ups
        self.turns: list[MockTurn] = []
        self._index = 0
        self._follow_ups = 0
        self.finished = False

    @property
    def current(self) -> InterviewQuestion:
        """지금 진행 중인 준비 질문."""
        return self.questions[self._index]

    def start(self) -> MockTurn:
        """첫 질문을 던진다."""
        return self._say(self.current.question, "question")

    def answer(self, text: str) -> MockTurn | None:
        """지원자의 답변을 받아 다음 면접관 발화(꼬리 질문/다음 질문)를 돌려준다. 끝나면 None."""
        if self.finished or not self.turns:
            raise RuntimeError("진행 중인 면접이 아닙니다(start() 먼저 호출하거나 이미 종료됨)")
        if not text.strip():
            raise ValueError("답변이 비어 있습니다")
        self.turns.append(
            MockTurn(
                speaker="candidate", text=text.strip(), question_id=self.current.id, kind="answer"
            )
        )
        has_next = self._index + 1 < len(self.questions)
        move = self._ask_interviewer()
        if move.action == "follow_up" and self._follow_ups >= self.max_follow_ups:
            logger.warning(
                "꼬리 질문 상한(%d회)에 도달해 다음 질문으로 넘어갑니다", self.max_follow_ups
            )
            move = _Move(action="next_question")
        if move.action == "follow_up" and move.utterance.strip():
            self._follow_ups += 1
            return self._say(move.utterance.strip(), "follow_up")
        if move.action == "end" or not has_next:
            self.finished = True
            return None
        self._index += 1
        self._follow_ups = 0
        return self._say(self.current.question, "question")

    def _say(self, text: str, kind: Literal["question", "follow_up"]) -> MockTurn:
        turn = MockTurn(speaker="interviewer", text=text, question_id=self.current.id, kind=kind)
        self.turns.append(turn)
        return turn

    def _history(self) -> str:
        label = {"interviewer": "면접관", "candidate": "지원자"}
        return "\n".join(f"{label[t.speaker]}: {t.text}" for t in self.turns)

    def _ask_interviewer(self) -> _Move:
        remaining = [
            {"id": q.id, "question": q.question} for q in self.questions[self._index + 1 :]
        ]
        prompt = load_prompt(
            "interview/mock_interviewer.md",
            company_name=self.brief.posting.company_name,
            job_title=self.brief.posting.job_title,
            max_follow_ups=self.max_follow_ups,
            remaining_questions=json.dumps(remaining, ensure_ascii=False),
            conversation_history=self._history(),
            follow_up_count=self._follow_ups,
        )
        return self.llm.complete_json(prompt.system, prompt.user, _Move, max_tokens=MOCK_MAX_TOKENS)

    def summarize(self, experiences: list[Experience]) -> MockSummary:
        """답변한 질문마다 피드백(꼬리 질문 답변 포함)을 받아 점수 평균과 반복 지적을 집계한다."""
        answers: dict[str, list[str]] = {}
        for t in self.turns:
            if t.kind == "answer":
                answers.setdefault(t.question_id, []).append(t.text)
        by_id = {q.id: q for q in self.questions}
        reviews: list[AnswerReview] = []
        errors: dict[str, str] = {}
        for qid, texts in answers.items():
            try:
                reviews.append(
                    review_answer(
                        by_id[qid], "\n".join(texts), self.brief, experiences, llm=self.llm
                    )
                )
            except Exception as exc:  # 한 질문의 실패가 요약 전체를 막지 않는다
                logger.exception("모의 면접 피드백 실패: %s", qid)
                errors[qid] = f"{type(exc).__name__}: {exc}"
        averages = (
            {
                axis: round(sum(getattr(r.scores, axis).score for r in reviews) / len(reviews), 2)
                for axis in AXES
            }
            if reviews
            else {}
        )
        problems = Counter(i.problem for r in reviews for i in r.improvements)
        return MockSummary(
            answered=len(answers),
            follow_ups_asked=sum(1 for t in self.turns if t.kind == "follow_up"),
            reviews=reviews,
            average_scores=averages,
            weakest_axis=min(averages, key=averages.__getitem__) if averages else None,
            common_improvements=[p for p, n in problems.most_common() if n > 1],
            errors=errors,
        )
