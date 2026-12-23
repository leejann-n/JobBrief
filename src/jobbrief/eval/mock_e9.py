"""E9 모의 면접 평가 실행(유료): 단가 실측·E9-a(면접관 첫 반응)·E9-c(종단 세션)·E9-b(피드백).

사전 등록: `docs/EVALUATION.md` "E9 모의 면접 사전 등록". 입력은 동결된 `e9_inputs.json`이다.
모든 결과는 호출마다 파일에 저장해, 중간에 멈춰도 같은 명령으로 이어서 할 수 있다.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jobbrief.analysis.experience import ExperienceStore
from jobbrief.analysis.news_policy import strip_news, strip_news_questions
from jobbrief.eval.performance import cost_usd
from jobbrief.interview.mock import MockSession
from jobbrief.interview.mock_checks import (
    follow_up_cap_violations,
    follow_up_violations,
    prepared_question_violations,
    structure_warnings,
    utterance_violations,
)
from jobbrief.interview.mock_select import select_questions
from jobbrief.interview.review import review_answer
from jobbrief.llm.client import LLMClient
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import InterviewQuestion, InterviewResult, MockRecord, MockTurn

INPUTS_PATH = Path("data/eval/mock_interview/e9_inputs.json")
KINDS = ("weak", "good")
V1_PROMPT_SHA = "cf042a254f7e2b445c1c5c9e95174c72eb6414f807162f466541f8257a8dd8a3"
# E9 v2 사전 등록(docs/EVALUATION.md): 면접관 프롬프트에 이 한 줄만 추가한다.
V2_LINE = "- 질문은 하나만, 물음표는 1개만 씁니다. 두 가지를 한 번에 묻지 않습니다."
V2_ANCHOR = "- 한 번에 질문 하나만 합니다."  # V2_LINE은 이 규칙 바로 아래 줄


def v2_prompt_is_v1_plus_registered_line(text: str) -> bool:
    """프롬프트가 'v1 + 등록된 한 줄(첫 규칙 바로 아래)'인지 확인한다(해시는 LF 정규화 기준)."""
    import hashlib

    lines = text.replace("\r\n", "\n").split("\n")
    hits = [i for i, line in enumerate(lines) if line == V2_LINE]
    if len(hits) != 1 or not lines[hits[0] - 1].startswith(V2_ANCHOR):
        return False
    rest = "\n".join(lines[: hits[0]] + lines[hits[0] + 1 :])
    return hashlib.sha256(rest.encode("utf-8")).hexdigest() == V1_PROMPT_SHA


AXES = ("answers_question", "specificity", "company_link", "delivery")
ROUNDS = 3
PROBE = (("iq-02", "weak"), ("iq-07", "good"), ("iq-13", "weak"))  # 단가 실측: 면접관 3회
PROBE_REVIEW = ("iq-01", "good")  # 단가 실측: 피드백 1회


@dataclass
class Fixtures:
    """동결된 입력과 데모 브리프·질문·경험."""

    inputs: dict[str, Any]
    brief: JobBrief
    questions: list[InterviewQuestion]  # 입력 파일의 순서(면접 순서)
    experiences: list[Experience]


def load_fixtures(root: Path) -> Fixtures:
    """`e9_inputs.json`과 같은 세트의 데모 브리프·질문·경험을 읽는다. 질문 문장이 다르면 예외."""
    inputs = json.loads((root / INPUTS_PATH).read_text("utf-8"))
    demo = root / "data" / "demo"
    brief_id = inputs["brief_id"]
    brief = strip_news(
        JobBrief.model_validate_json((demo / "briefs" / f"{brief_id}.json").read_text("utf-8-sig"))
    )
    result = strip_news_questions(
        InterviewResult.model_validate_json(
            (demo / "interview" / f"{brief_id}.interview.json").read_text("utf-8")
        )
    )
    if result.set_id != inputs["set_id"]:
        raise ValueError(f"질문 세트가 다릅니다: {result.set_id} != {inputs['set_id']}")
    by_id = {q.id: q for q in result.questions}
    questions = []
    for item in inputs["items"]:
        q = by_id[item["question_id"]]
        if q.question != item["question"]:
            raise ValueError(f"입력의 질문 문장이 세트와 다릅니다: {q.id}")
        questions.append(q)
    return Fixtures(inputs, brief, questions, ExperienceStore(demo / "experiences.json").load())


class _Capture:
    """`complete_json` 결과(면접관의 원래 action·target_weakness)를 기록하는 얇은 래퍼."""

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner
        self.moves: list[dict[str, Any]] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def complete(self, system: str, user: str, **kw: Any) -> str:
        return self._inner.complete(system, user, **kw)

    def complete_json(self, system: str, user: str, schema: type, **kw: Any) -> Any:
        out = self._inner.complete_json(system, user, schema, **kw)
        if hasattr(out, "action"):
            self.moves.append(out.model_dump())
        return out


def measure(llm: Any, fn: Callable[[], Any]) -> tuple[Any, float, dict[str, int], float]:
    """`fn`을 실행해 (결과, 걸린 초, 토큰 사용량 차이, 비용 $)를 돌려준다."""
    before = llm.usage.snapshot()
    start = time.perf_counter()
    result = fn()
    seconds = time.perf_counter() - start
    after = llm.usage.snapshot()
    delta = {k: after[k] - before[k] for k in after}
    return result, round(seconds, 3), delta, round(cost_usd(delta), 5)


def first_reaction(
    fx: Fixtures, qid: str, kind: str, llm: LLMClient, *, round_no: int
) -> dict[str, Any]:
    """질문 `qid`에서 지원자가 `kind`(weak|good) 답변을 낸 직후 면접관의 첫 반응 한 건."""
    item = next(i for i in fx.inputs["items"] if i["question_id"] == qid)
    answer = item[kind]["text"]
    ids = [q.id for q in fx.questions]
    cap = _Capture(llm)
    question = fx.questions[ids.index(qid)]
    start = MockRecord(
        brief_id=fx.brief.id,
        set_id=fx.inputs["set_id"],
        question_ids=ids,
        turns=[
            MockTurn(
                speaker="interviewer", text=question.question, question_id=qid, kind="question"
            )
        ],
    )
    session = MockSession.resume(fx.brief, fx.questions, start, llm=cap)  # type: ignore[arg-type]
    turn, seconds, usage, cost = measure(llm, lambda: session.answer(answer))
    outcome = "end" if turn is None else turn.kind
    follow_up = turn.text if turn is not None and turn.kind == "follow_up" else ""
    following = ids.index(qid) + 1
    prepared_ok = (
        turn.text == fx.questions[following].question
        if turn is not None and turn.kind == "question"
        else True
    )
    return {
        "round": round_no,
        "question_id": qid,
        "kind": kind,
        "answer": answer,
        "outcome": outcome,  # follow_up | question | end
        "follow_up": follow_up,
        "raw_move": cap.moves[-1] if cap.moves else {},
        "c3_violations": utterance_violations(follow_up) if follow_up else [],
        "c2_prepared_ok": prepared_ok,
        "seconds": seconds,
        "usage": usage,
        "cost": cost,
    }


def _load(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text("utf-8")) if path.exists() else []


def _save(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_a(fx: Fixtures, llm: LLMClient, out: Path, rounds: int = ROUNDS) -> list[dict[str, Any]]:
    """E9-a: 3회 × 질문 8 × 답변 2종 = 48건. 이미 저장된 건은 건너뛴다(이어하기)."""
    rows = _load(out)
    done = {(r["round"], r["question_id"], r["kind"]) for r in rows}
    for round_no in range(1, rounds + 1):
        for item in fx.inputs["items"]:
            for kind in KINDS:
                key = (round_no, item["question_id"], kind)
                if key in done:
                    continue
                rows.append(first_reaction(fx, key[1], kind, llm, round_no=round_no))
                _save(out, rows)
    return rows


def review_one(fx: Fixtures, qid: str, kind: str, llm: LLMClient, *, rep: int) -> dict[str, Any]:
    """질문 `qid`의 `kind` 답변 하나를 피드백받는다(기존 설정 그대로, 면접관 effort 지정 없음)."""
    item = next(i for i in fx.inputs["items"] if i["question_id"] == qid)
    question = next(q for q in fx.questions if q.id == qid)
    review, seconds, usage, cost = measure(
        llm,
        lambda: review_answer(question, item[kind]["text"], fx.brief, fx.experiences, llm=llm),
    )
    return {
        "rep": rep,
        "question_id": qid,
        "kind": kind,
        "scores": {a: getattr(review.scores, a).score for a in AXES},
        "c4_warnings": structure_warnings(review),
        "notes": review.notes,
        "seconds": seconds,
        "usage": usage,
        "cost": cost,
    }


def run_b(fx: Fixtures, llm: LLMClient, out: Path, reps: int = ROUNDS) -> list[dict[str, Any]]:
    """E9-b: 8쌍 × 2종 × 3회 = 48건 피드백. 이어하기 지원."""
    rows = _load(out)
    done = {(r["rep"], r["question_id"], r["kind"]) for r in rows}
    for rep in range(1, reps + 1):
        for item in fx.inputs["items"]:
            for kind in KINDS:
                if (rep, item["question_id"], kind) in done:
                    continue
                rows.append(review_one(fx, item["question_id"], kind, llm, rep=rep))
                _save(out, rows)
    return rows


def run_session(fx: Fixtures, persona: str, llm: LLMClient) -> dict[str, Any]:
    """E9-c: 질문 5개 종단 한 판. 주 답변은 `persona` 답변, 꼬리 질문에는 고정 답변을 쓴다."""
    spec = fx.inputs["e9c"]
    by_id = {q.id: q for q in fx.questions}
    questions = [by_id[i] for i in spec["question_ids"]]
    if [q.id for q in select_questions(fx.questions, len(questions))] != spec["question_ids"]:
        raise ValueError("E9-c 질문 5개가 선택 함수의 결과와 다릅니다")
    answers = {i["question_id"]: i[persona]["text"] for i in fx.inputs["items"]}
    follow_answer = spec["followup_answers"][persona]
    cap = _Capture(llm)
    session = MockSession(fx.brief, questions, llm=cap)  # type: ignore[arg-type]
    turn = session.start()
    calls: list[dict[str, Any]] = []
    while True:
        text = answers[turn.question_id] if turn.kind == "question" else follow_answer
        nxt, seconds, usage, cost = measure(llm, lambda t=text: session.answer(t))
        calls.append(
            {
                "question_id": turn.question_id,
                "action": cap.moves[-1]["action"] if cap.moves else "",
                "seconds": seconds,
                "usage": usage,
                "cost": cost,
            }
        )
        if nxt is None:
            break
        turn = nxt
    summary, s_seconds, s_usage, s_cost = measure(llm, lambda: session.summarize(fx.experiences))
    record = session.to_record(set_id=fx.inputs["set_id"], summary=summary)
    return {
        "persona": persona,
        "record": record.model_dump(mode="json"),
        "interviewer_calls": calls,
        "summary": {"seconds": s_seconds, "usage": s_usage, "cost": s_cost},
        "c1_violations": follow_up_cap_violations(session.turns, session.max_follow_ups),
        "c2_violations": prepared_question_violations(session.turns, questions),
        "c3_violations": follow_up_violations(session.turns),
        "c4_warnings": {r.question_id: structure_warnings(r) for r in summary.reviews},
    }


def project_cost(probe: dict[str, Any]) -> dict[str, Any]:
    """단가 실측 결과로 E9 전체 비용을 예상한다. 사전 등록 예상 $5.0(상한 $7)과 비교한다."""
    interviewer = [c["cost"] for c in probe["reactions"]]
    unit_i = sum(interviewer) / len(interviewer)
    unit_r = probe["review"]["cost"]
    spent = sum(interviewer) + unit_r
    a, b = 48 * unit_i, 48 * unit_r
    c = 2 * (8 * unit_i + 5 * unit_r)  # 세션당 면접관 호출 약 8회 + 피드백 5회
    total = spent + a + b + c
    return {
        "unit_interviewer": round(unit_i, 5),
        "unit_review": round(unit_r, 5),
        "probe_spent": round(spent, 4),
        "projected": {"a": round(a, 3), "b": round(b, 3), "c": round(c, 3)},
        "projected_total": round(total, 3),
        "registered": {"unit_interviewer": 0.0104, "unit_review": 0.0708, "total": 5.0, "cap": 7.0},
        "ratio_to_registered": round(total / 5.0, 3),
        "within_30_percent": 0.7 <= total / 5.0 <= 1.3,
    }
