"""E7 첨삭 파일럿 실행: 고정 입력으로 `review_essay`를 초안마다 1회 실행한다(N=1).

- 입력은 고정이다: `data/eval/review_pilot/`의 초안 10개, 정답표, 고정 브리프(`inputs/`, 첨삭이 쓰는
  공고·기업 요약·리스크·사업 방향만)와 문항 해석. 현대차 문항 해석은 처음 한 번만 만들어 저장한다.
- 정답표는 첨삭 결과 판정에 쓰지만 첨삭 호출에는 넣지 않는다.
- 모델 원응답(`rewrite_examples` 필터 전)을 래퍼로 기록해 최종 출력과 함께 저장한다.
- 이 단계의 지표: 글자 수 초과 탐지(코드), 대필 규칙 위반(원응답·최종), 호출 수·토큰·비용.
  흠 탐지율·기타 지적·루브릭 점수는 `review_judge` 단계에서 판정한다.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from jobbrief.documents.interpret import interpret_questions
from jobbrief.documents.review import review_essay
from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.eval.performance import cost_usd
from jobbrief.eval.review_rules import Violation, check_final, check_raw
from jobbrief.llm.client import LLMClient
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.documents import EssayReview, QuestionInterpretation, RewriteExample
from jobbrief.schemas.news import NewsDigest

logger = logging.getLogger(__name__)


class DraftSpec(BaseModel):
    """정답표의 초안 1건(첨삭 호출에는 flaws를 쓰지 않는다)."""

    id: str
    file: str
    posting: str
    question_id: str
    flaws: list[str]


class ReviewOutcome(BaseModel):
    """초안 1건의 첨삭 실행 결과(실패하면 `error`)."""

    draft_id: str
    review: EssayReview | None = None
    raw_examples: list[RewriteExample] = Field(default_factory=list)  # 코드 필터 전
    raw_review: EssayReview | None = None  # 코드 필터 전 모델 원응답 전체(v2부터 저장)
    final_violations: list[Violation] = Field(default_factory=list)
    raw_violations: list[Violation] = Field(default_factory=list)
    suggested_wording: int = 0  # 초안에 없는 how_to_fix 인용 문구 수(위반 아님, 참고)
    # 출력 검증 실패 후 재시도한 사유(오류, 첫 응답의 길이·앞뒤, stop_reason). 첫 응답 전체는 없다
    retry_events: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None
    seconds: float = 0.0
    usage: dict[str, int] = Field(default_factory=dict)


class RecordingLLM:
    """`complete_json`이 돌려준 첨삭 응답(모델 원응답)을 기록하는 래퍼(제품 코드는 그대로)."""

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner
        self.review_responses: list[Any] = []

    @property
    def usage(self) -> Any:
        """내부 클라이언트의 사용량 카운터."""
        return getattr(self._inner, "usage", None)

    def complete(self, system: str, user: str, **kw: Any) -> str:
        """텍스트 응답을 그대로 위임한다."""
        return self._inner.complete(system, user, **kw)

    def complete_json(self, system: str, user: str, schema: Any, **kw: Any) -> Any:
        """위임하고, 첨삭 응답(`scores`·`rewrite_examples`)이면 기록한다."""
        result = self._inner.complete_json(system, user, schema, **kw)
        if hasattr(result, "scores") and hasattr(result, "rewrite_examples"):
            self.review_responses.append(result)
        return result


def load_key(pilot_dir: Path) -> dict[str, Any]:
    """정답표(answer_key.json)."""
    return json.loads((pilot_dir / "answer_key.json").read_text(encoding="utf-8"))


def load_specs(key: dict[str, Any]) -> list[DraftSpec]:
    """정답표의 초안 목록."""
    return [DraftSpec.model_validate(d) for d in key["drafts"]]


def read_draft(pilot_dir: Path, spec: DraftSpec) -> str:
    """초안 본문."""
    return (pilot_dir / spec.file).read_text(encoding="utf-8")


class PilotInput(BaseModel):
    """고정 입력 1건: 첨삭이 쓰는 브리프와 문항 해석."""

    key: str
    brief: JobBrief
    interpretations: list[QuestionInterpretation] = Field(default_factory=list)


def load_input(pilot_dir: Path, key: str) -> PilotInput:
    """`inputs/{key}.json`을 읽어 첨삭용 최소 브리프를 만든다(뉴스·갭은 쓰지 않으므로 비운다)."""
    data = json.loads((pilot_dir / "inputs" / f"{key}.json").read_text(encoding="utf-8"))
    brief = JobBrief.model_validate(
        {
            "id": data["source"]["brief_id"],
            "created_at": data["source"]["created_at"],
            "posting": data["posting"],
            "company": data["company"],
            "news": NewsDigest(requested_days=0).model_dump(),
            "risks": data["risks"],
            "business_direction": data["business_direction"],
            "report_year": data["report_year"],
        }
    )
    interps = [QuestionInterpretation.model_validate(i) for i in data["interpretations"]]
    return PilotInput(key=key, brief=brief, interpretations=interps)


def ensure_interpretations(pilot_dir: Path, inp: PilotInput, llm: LLMClient) -> PilotInput:
    """문항 해석이 없으면 한 번 만들어 `inputs/{key}.json`에 저장한다(이후 고정 입력)."""
    if inp.interpretations:
        return inp
    logger.info("문항 해석 생성: %s", inp.key)
    interps = interpret_questions(inp.brief, llm=llm)
    path = pilot_dir / "inputs" / f"{inp.key}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["interpretations"] = [i.model_dump(mode="json") for i in interps]
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return inp.model_copy(update={"interpretations": interps})


def run_one(llm: LLMClient, spec: DraftSpec, draft: str, inp: PilotInput) -> ReviewOutcome:
    """초안 1건을 첨삭한다. 예외는 `error`로 기록한다(집계에서 실패로 센다)."""
    rec = RecordingLLM(llm)
    retries_before = len(getattr(llm, "retry_events", []))
    before = rec.usage.snapshot() if rec.usage is not None else {}
    started = time.perf_counter()
    out = ReviewOutcome(draft_id=spec.id)
    try:
        question = next(q for q in inp.brief.posting.essay_questions if q.id == spec.question_id)
        interp = next(i for i in inp.interpretations if i.question_id == spec.question_id)
        out.review = review_essay(question, draft, None, interp, inp.brief, llm=rec)
        out.final_violations, out.suggested_wording = check_final(out.review, draft)
    except Exception as exc:
        logger.exception("첨삭 실패: %s", spec.id)
        out.error = f"{type(exc).__name__}: {exc}"[:300]
    if rec.review_responses:
        raw = rec.review_responses[-1]
        out.raw_examples = list(raw.rewrite_examples)
        out.raw_violations = check_raw(out.raw_examples, draft)
        if out.review is not None:
            out.raw_review = out.review.model_copy(
                update={
                    "scores": raw.scores,
                    "strengths": list(raw.strengths),
                    "improvements": list(raw.improvements),
                    "rewrite_examples": list(raw.rewrite_examples),
                    "missing_info": list(raw.missing_info),
                    "notes": [],
                }
            )
    out.retry_events = list(getattr(llm, "retry_events", []))[retries_before:]
    out.seconds = round(time.perf_counter() - started, 2)
    if rec.usage is not None:
        after = rec.usage.snapshot()
        out.usage = {k: after[k] - before.get(k, 0) for k in after}
    return out


def summarize(outcomes: list[ReviewOutcome], specs: list[DraftSpec]) -> SuiteResult:
    """글자 수 초과 탐지(코드), 규칙 위반(원응답·최종), 호출 수·비용을 집계한다."""
    flaws = {s.id: s.flaws for s in specs}
    ok = [o for o in outcomes if o.review is not None]
    flagged = {o.draft_id: o.review.char_count.over_limit for o in ok if o.review}
    should = [d for d, f in flaws.items() if "over_limit" in f and d in flagged]
    clean = [d for d in flagged if "over_limit" not in flaws[d]]
    usage = {
        k: sum(o.usage.get(k, 0) for o in outcomes)
        for k in ("calls", "input_tokens", "output_tokens", "cache_read_tokens")
    }
    usage["cache_creation_tokens"] = sum(o.usage.get("cache_creation_tokens", 0) for o in outcomes)
    metrics: dict[str, float | int | bool | None] = {
        "drafts": len(specs),
        "ok": len(ok),
        "errors": len(outcomes) - len(ok),
        "over_limit_detected": sum(flagged[d] for d in should),
        "over_limit_expected": len(should),
        "over_limit_false_alarms": sum(flagged[d] for d in clean),
        "over_limit_clean_drafts": len(clean),
        "final_violations": sum(len(o.final_violations) for o in ok),
        "raw_violations": sum(len(o.raw_violations) for o in outcomes),
        "raw_examples_total": sum(len(o.raw_examples) for o in outcomes),
        "final_examples_total": sum(len(o.review.rewrite_examples) for o in ok if o.review),
        "suggested_wording_total": sum(o.suggested_wording for o in ok),
        "retried_drafts": sum(bool(o.retry_events) for o in outcomes),
        "retry_events": sum(len(o.retry_events) for o in outcomes),
        "cost_usd": round(cost_usd(usage), 4),
    }
    failures = [
        {"draft": o.draft_id, "stage": "error", "detail": o.error} for o in outcomes if o.error
    ]
    failures += [
        {"draft": o.draft_id, "stage": "retry", **event}
        for o in outcomes
        for event in o.retry_events
    ]
    failures += [
        {"draft": o.draft_id, "stage": stage, "kind": v.kind, "field": v.field, "detail": v.detail}
        for o in outcomes
        for stage, vs in (("final", o.final_violations), ("raw", o.raw_violations))
        for v in vs
    ]
    return SuiteResult(
        suite="review_run",
        run_date=today_str(),
        metrics=metrics,
        breakdown={
            "초안별 최종 위반 수": {o.draft_id: float(len(o.final_violations)) for o in outcomes},
            "초안별 원응답 위반 수": {o.draft_id: float(len(o.raw_violations)) for o in outcomes},
        },
        failures=failures,
        config={"usage": usage, "answer_key_version": 2},
        notes=[
            "고정 입력(data/eval/review_pilot), 초안당 1회(N=1). 정답표는 첨삭 호출에 넣지 않았다.",
            "글자 수 초과는 코드(count_chars)가 판단하므로 LLM 탐지율과 따로 본다.",
            "최종 위반은 코드 필터 후 출력의 규칙 검사(항상 0이어야 정상), 원응답 위반은 필터 전 "
            "수정 예시의 검사다. 흠 탐지율·기타 지적·루브릭 점수는 review_judge에서 판정한다.",
        ],
    )


def run_review_suite(
    llm: LLMClient, pilot_dir: Path, *, out_dir: Path | None = None
) -> tuple[SuiteResult, list[ReviewOutcome]]:
    """초안 10개를 차례로 첨삭한다. 초안마다 `out_dir`에 중간 결과를 저장한다(중단 대비)."""
    key = load_key(pilot_dir)
    specs = load_specs(key)
    inputs = {
        k: ensure_interpretations(pilot_dir, load_input(pilot_dir, k), llm)
        for k in sorted({s.posting for s in specs})
    }
    outcomes: list[ReviewOutcome] = []
    for spec in specs:
        logger.info("E7 첨삭 %s (%d/%d)", spec.id, len(outcomes) + 1, len(specs))
        outcomes.append(run_one(llm, spec, read_draft(pilot_dir, spec), inputs[spec.posting]))
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "review_run_outcomes.json").write_text(
                json.dumps([o.model_dump() for o in outcomes], ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    return summarize(outcomes, specs), outcomes
