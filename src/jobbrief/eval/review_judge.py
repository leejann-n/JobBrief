"""E7 첨삭 judge(LLM): 흠 유형 블라인드 분류 + 루브릭 5축 채점. 초안당 호출 2회.

- 흠 유형 분류는 첨삭의 지적 텍스트만 보고 한다(초안·정답표를 보지 못한다). 분류 결과를 정답표와
  비교하는 집계는 `review_detect.py`(코드)가 한다.
- 루브릭 채점은 문항·초안·첨삭 결과를 보고 `rubrics.md` E7 구간 기준으로 한다(정답표는 보지 못한다).
- judge는 생성과 같은 모델이다(자기 출력 채점 편향 가능). 사람 채점 3건으로는 보정할 수 없어
  루브릭 점수는 비보정 참고값이다.
"""

from __future__ import annotations

import json
import logging
import statistics
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator

from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.eval.gap_rubric import NA, AxisScore, Score, item_mean
from jobbrief.eval.performance import cost_usd
from jobbrief.eval.review_detect import (
    AXIS_FOR_FLAW,
    LLM_FLAWS,
    TAG_CATEGORIES,
    DraftDetection,
    aggregate,
    judge_draft,
)
from jobbrief.eval.review_pilot import load_input, load_key, load_specs, read_draft
from jobbrief.eval.review_sheet import AXES, AXIS_LABELS, format_review, list_findings
from jobbrief.llm.client import LLMClient, LLMOutputError
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.documents import EssayReview

logger = logging.getLogger(__name__)

JUDGE_MAX_TOKENS = 4096
TARGET_MEAN = 4.0
_RUBRIC_START, _RUBRIC_END = "<!-- E7 -->", "<!-- /E7 -->"


class TagItem(BaseModel):
    """지적 1개의 분류(복수 가능, `none`은 단독)."""

    id: str
    categories: list[str]
    note: str = ""

    @field_validator("categories")
    @classmethod
    def _check(cls, value: list[str]) -> list[str]:
        bad = [c for c in value if c not in TAG_CATEGORIES]
        if bad or not value or ("none" in value and len(value) > 1):
            raise ValueError(f"분류가 올바르지 않습니다: {value} (허용: {TAG_CATEGORIES})")
        return value


class TagResponse(BaseModel):
    """흠 유형 분류 judge의 응답."""

    findings: list[TagItem]


class ReviewRubricScores(BaseModel):
    """첨삭 품질 5축 점수(루브릭 judge 응답 스키마)."""

    diagnosis: AxisScore
    actionability: AxisScore
    grounded: AxisScore
    coverage: AxisScore
    integrity: AxisScore

    def values(self) -> dict[str, Score]:
        """축 → 점수(1~5 또는 'NA')."""
        return {a: getattr(self, a).score for a in AXES}

    def mean(self) -> float | None:
        """NA를 뺀 축 평균(숫자 축이 없으면 None)."""
        return item_mean(self.values())


class JudgedDraft(BaseModel):
    """초안 1건의 judge 결과(실패한 호출은 `error`)."""

    draft_id: str
    tags: dict[str, list[str]] = Field(default_factory=dict)
    tag_notes: dict[str, str] = Field(default_factory=dict)
    missing_tag_ids: list[str] = Field(default_factory=list)
    scores: ReviewRubricScores | None = None
    detection: DraftDetection | None = None
    error: str | None = None


def load_rubric(path: Path) -> str:
    """`rubrics.md`의 E7 구간(마커 사이)을 읽는다. 마커가 없으면 ValueError."""
    text = path.read_text(encoding="utf-8")
    if _RUBRIC_START not in text or _RUBRIC_END not in text:
        raise ValueError(f"{path}에 {_RUBRIC_START} … {_RUBRIC_END} 구간이 없습니다")
    return text.split(_RUBRIC_START, 1)[1].split(_RUBRIC_END, 1)[0].strip()


def tag_inputs(review: EssayReview) -> list[tuple[str, str]]:
    """흠 유형 분류 대상: 개선점(I)·수정 예시 이유(E)·확인 질문(Q)·점수 이유(R). 강점(S) 제외."""
    out = []
    for fid, text in list_findings(review):
        if fid[0] == "S":
            continue
        if fid[0] == "E":
            text = review.rewrite_examples[int(fid[1:]) - 1].reason  # 원문·제안은 보여주지 않는다
        out.append((fid, text))
    return out


def tag_review(
    llm: LLMClient, review: EssayReview
) -> tuple[dict[str, list[str]], dict[str, str], list[str]]:
    """지적을 흠 유형으로 분류한다(초안·정답표를 주지 않음). (id → 분류, id → 메모, 빠진 id)."""
    items = tag_inputs(review)
    text = "\n".join(f"[{fid}] {t}" for fid, t in items)
    prompt = load_prompt("shared/judge_review_flags.md", findings_text=text)
    response = llm.complete_json(
        prompt.system, prompt.user, TagResponse, max_tokens=JUDGE_MAX_TOKENS
    )
    expected = [fid for fid, _ in items]
    tags = {t.id: t.categories for t in response.findings if t.id in expected}
    notes = {t.id: t.note for t in response.findings if t.id in expected}
    return tags, notes, [fid for fid in expected if fid not in tags]


def judge_rubric(
    llm: LLMClient,
    question_text: str,
    char_limit: int | None,
    draft: str,
    review: EssayReview,
    rubric: str,
) -> ReviewRubricScores:
    """첨삭 결과 1개를 루브릭 5축으로 채점한다(judge 1회)."""
    prompt = load_prompt(
        "shared/judge_review.md",
        rubric=rubric,
        question_text=question_text,
        char_limit=f"{char_limit}자" if char_limit else "제한 없음",
        draft=draft.strip(),
        review_text=format_review(review),
    )
    return llm.complete_json(
        prompt.system, prompt.user, ReviewRubricScores, max_tokens=JUDGE_MAX_TOKENS
    )


def aggregate_rubric(items: list[Mapping[str, Score]]) -> dict[str, float | int | None]:
    """축별 평균(NA 제외)·축별 NA 건수·전체 평균(항목 평균의 평균)."""
    out: dict[str, float | int | None] = {}
    for axis in AXES:
        nums = [s[axis] for s in items if s[axis] != NA]
        out[f"mean_{axis}"] = round(statistics.fmean(nums), 3) if nums else None
        out[f"na_{axis}"] = sum(s[axis] == NA for s in items)
    means = [m for s in items if (m := item_mean(s)) is not None]
    out["mean_overall"] = round(statistics.fmean(means), 3) if means else None
    return out


def _usage_delta(llm: LLMClient, before: dict[str, int]) -> dict[str, int]:
    usage = getattr(llm, "usage", None)
    after = usage.snapshot() if usage is not None else {}
    return {k: after[k] - before.get(k, 0) for k in after}


def _snapshot(llm: LLMClient) -> dict[str, int]:
    usage = getattr(llm, "usage", None)
    return usage.snapshot() if usage is not None else {}


def summarize(
    judged: list[JudgedDraft], specs_n: int, usage: dict[str, dict[str, int]]
) -> SuiteResult:
    """탐지·오탐(유형), 기타 지적, 루브릭 점수, 비용을 요약한다."""
    ok = [j for j in judged if j.detection is not None]
    scored = [j for j in judged if j.scores is not None]
    detection = [j.detection for j in ok if j.detection]
    agg = aggregate(detection)
    by_flaw = agg.pop("_by_flaw")
    metrics: dict[str, float | int | bool | None] = {
        "drafts": specs_n,
        "tagged": len(ok),
        "scored": len(scored),
        "judge_errors": sum(j.error is not None for j in judged),
    }
    metrics |= agg
    rubric = aggregate_rubric([j.scores.values() for j in scored if j.scores])
    metrics |= rubric
    mean_all = rubric["mean_overall"]
    metrics |= {
        "rubric_target": TARGET_MEAN,
        "rubric_passed": None if mean_all is None else mean_all >= TARGET_MEAN,
    }
    total = {
        k: sum(u.get(k, 0) for u in usage.values())
        for k in ("calls", "input_tokens", "output_tokens")
    }
    total["cache_read_tokens"] = 0
    total["cache_creation_tokens"] = 0
    metrics["cost_usd"] = round(cost_usd(total), 4)
    metrics["cost_usd_tag"] = round(cost_usd(usage.get("tag", {})), 4)
    metrics["cost_usd_rubric"] = round(cost_usd(usage.get("rubric", {})), 4)
    failures: list[dict[str, Any]] = [
        {"draft": j.draft_id, "kind": "judge_error", "detail": j.error} for j in judged if j.error
    ]
    for d in detection:
        failures += [
            {"draft": d.draft_id, "kind": "missed_flaw", "flaw": f}
            for f in d.planted
            if f not in d.detected
        ]
        failures += [
            {"draft": d.draft_id, "kind": "type_false_alarm", "flaw": f} for f in d.false_alarms
        ]
    failures += [
        {"draft": j.draft_id, "kind": "low_axis", "axis": a, "score": s}
        for j in scored
        if j.scores
        for a, s in j.scores.values().items()
        if s != NA and s <= 3
    ]
    return SuiteResult(
        suite="review_judge",
        run_date=today_str(),
        metrics=metrics,
        breakdown={
            "유형별 탐지율(탐지/심은 초안)": {
                f: round(c["탐지"] / c["심은 초안"], 3)
                for f, c in by_flaw.items()
                if c["심은 초안"]
            },
            "유형별 오탐률(오탐/흠 없는 초안)": {
                f: round(c["오탐"] / c["흠 없는 초안"], 3)
                for f, c in by_flaw.items()
                if c["흠 없는 초안"]
            },
            "초안별 루브릭 평균(5축, NA 제외)": {
                j.draft_id: round(m, 2)
                for j in scored
                if j.scores and (m := j.scores.mean()) is not None
            },
        },
        failures=failures,
        config={
            "axes": AXIS_LABELS,
            "axis_for_flaw": AXIS_FOR_FLAW,
            "llm_flaws": list(LLM_FLAWS),
            "usage": usage,
            "counts_by_flaw": by_flaw,
            "items": [j.model_dump() for j in judged],
        },
        notes=[
            "흠 유형 분류 judge는 첨삭의 지적 텍스트만 보고 분류했다(초안·정답표 비공개). "
            "탐지·오탐 판정은 정답표 v2 scoring_rules를 코드(review_detect.py)로 적용한 것이다. "
            "글자 수 지적은 제외했다.",
            "유형 오탐률은 흠이 없는 (초안, 유형) 쌍 기준이다. 흠 정의(관련어 0개)보다 첨삭이 "
            "더 엄격하게 보는 지적(예: '회사 연결이 약하다')도 오탐으로 집계된다.",
            "judge는 생성과 같은 모델이라 자기 출력 채점 편향이 있을 수 있고, 사람 채점이 3건이라 "
            "보정하지 못했다. 루브릭 점수는 비보정 참고값이다. 단일 실행(N=1)이다.",
        ],
    )


def run_review_judge_suite(
    llm: LLMClient,
    outputs: dict[str, Any],
    pilot_dir: Path,
    rubric: str,
    *,
    out_dir: Path | None = None,
) -> SuiteResult:
    """성공한 첨삭마다 분류 1회 + 루브릭 1회. 초안마다 `out_dir`에 중간 결과를 저장한다."""
    from jobbrief.eval.review_pilot import ReviewOutcome

    specs = {s.id: s for s in load_specs(load_key(pilot_dir))}
    inputs = {k: load_input(pilot_dir, k) for k in {s.posting for s in specs.values()}}
    outcomes = [ReviewOutcome.model_validate(o) for o in outputs["outcomes"]]
    judged: list[JudgedDraft] = []
    usage: dict[str, dict[str, int]] = {"tag": {}, "rubric": {}}
    for o in outcomes:
        if o.review is None:
            continue
        spec = specs[o.draft_id]
        rec = JudgedDraft(draft_id=o.draft_id)
        question = next(
            q
            for q in inputs[spec.posting].brief.posting.essay_questions
            if q.id == spec.question_id
        )
        try:
            before = _snapshot(llm)
            rec.tags, rec.tag_notes, rec.missing_tag_ids = tag_review(llm, o.review)
            _add(usage["tag"], _usage_delta(llm, before))
            before = _snapshot(llm)
            rec.scores = judge_rubric(
                llm,
                question.text,
                question.char_limit,
                read_draft(pilot_dir, spec),
                o.review,
                rubric,
            )
            _add(usage["rubric"], _usage_delta(llm, before))
            all_scores = {
                k: getattr(o.review.scores, k).score
                for k in ("intent_fit", "structure", "specificity", "company_fit", "readability")
            }
            rec.detection = judge_draft(o.draft_id, spec.flaws, rec.tags, all_scores)
        except LLMOutputError as exc:
            logger.error("judge 실패: %s (%s)", o.draft_id, exc)
            rec.error = str(exc)[:200]
        judged.append(rec)
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "review_judge_items.json").write_text(
                json.dumps([j.model_dump() for j in judged], ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    result = summarize(judged, len(outcomes), usage)
    result.config |= {"rubric": "data/eval/rubrics.md E7", "answer_key_version": 2}
    return result


def _add(total: dict[str, int], delta: dict[str, int]) -> None:
    for k, v in delta.items():
        total[k] = total.get(k, 0) + v
