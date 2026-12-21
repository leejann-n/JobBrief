"""E6 갭 분석 루브릭 채점(LLM-judge): 5축 × 1~5점.

- 루브릭 문장은 `data/eval/rubrics.md`의 E6 구간을 그대로 judge 프롬프트에 넣는다
  (사람 채점과 같은 기준).
- judge는 생성과 같은 모델이다(자기 출력 채점 편향 가능). 사람 채점과의 상관을 확인하기 전에는
  점수를 참고값으로만 쓴다. 파일럿은 사람 채점이 3건이라 확인할 수 없다.
"""

from __future__ import annotations

import json
import logging
import statistics
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, field_validator

from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.eval.gap_consistency import GapPair, RunOutcome
from jobbrief.llm.client import LLMClient, LLMOutputError
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.brief import GapAnalysis
from jobbrief.schemas.experience import Experience

logger = logging.getLogger(__name__)

AXES = ("accuracy", "evidence", "actionability", "coverage", "no_exaggeration")
AXIS_LABELS = {
    "accuracy": "정확성",
    "evidence": "근거성",
    "actionability": "실행 가능성",
    "coverage": "누락 없음",
    "no_exaggeration": "과장 없음",
}
TARGET_MEAN = 4.0
JUDGE_MAX_TOKENS = 4096
_RUBRIC_START, _RUBRIC_END = "<!-- E6 -->", "<!-- /E6 -->"


NA = "NA"  # 해당 없는 축(예: partial·none 판정이 없어 보완 방법을 볼 수 없음). 평균에서 제외한다.
Score = int | Literal["NA"]


def parse_score(value: Any) -> Score:
    """점수 입력(정수, 숫자 문자열, 'NA'/'N/A')을 1~5 정수 또는 'NA'로 바꾼다. 아니면 ValueError."""
    if isinstance(value, str):
        text = value.strip().upper()
        if text in (NA, "N/A"):
            return NA
        if text.lstrip("-").isdigit():
            value = int(text)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 5:
        raise ValueError(f"점수는 1~5 정수 또는 NA여야 합니다: {value!r}")
    return value


class AxisScore(BaseModel):
    """축 하나의 점수(1~5 또는 NA)와 이유."""

    score: Score
    note: str = ""

    @field_validator("score", mode="before")
    @classmethod
    def _check_score(cls, value: Any) -> Score:
        return parse_score(value)


def item_mean(scores: Mapping[str, Score]) -> float | None:
    """한 항목의 축 평균. NA 축은 제외하고, 숫자 축이 하나도 없으면 None."""
    nums = [v for v in scores.values() if v != NA]
    return statistics.fmean(nums) if nums else None


def aggregate_scores(items: list[Mapping[str, Score]]) -> dict[str, float | int | None]:
    """항목별 5축 점수를 집계한다: 축별 평균(NA 제외)·축별 NA 건수·전체 평균(항목 평균의 평균)."""
    out: dict[str, float | int | None] = {}
    for axis in AXES:
        nums = [s[axis] for s in items if s[axis] != NA]
        out[f"mean_{axis}"] = round(statistics.fmean(nums), 3) if nums else None
        out[f"na_{axis}"] = sum(s[axis] == NA for s in items)
    means = [m for s in items if (m := item_mean(s)) is not None]
    out["items_all_na"] = len(items) - len(means)
    out["mean_overall"] = round(statistics.fmean(means), 3) if means else None
    return out


class RubricScores(BaseModel):
    """5축 점수. judge 응답 스키마이기도 하다."""

    accuracy: AxisScore
    evidence: AxisScore
    actionability: AxisScore
    coverage: AxisScore
    no_exaggeration: AxisScore

    def values(self) -> dict[str, Score]:
        """축 → 점수(1~5 또는 'NA')."""
        return {a: getattr(self, a).score for a in AXES}

    def mean(self) -> float | None:
        """NA를 뺀 축 평균(숫자 축이 없으면 None)."""
        return item_mean(self.values())


class JudgedOutput(BaseModel):
    """실행 결과 1개에 대한 judge 점수(실패하면 `error`)."""

    item_id: str
    pair: str
    run: int
    scores: RubricScores | None = None
    error: str | None = None


def item_id(pair: str, run: int) -> str:
    """점검·채점에서 쓰는 항목 id(`posting_a#3`)."""
    return f"{pair}#{run}"


def load_rubric(path: Path) -> str:
    """`rubrics.md`의 E6 구간(마커 사이)을 읽는다. 마커가 없으면 ValueError."""
    text = path.read_text(encoding="utf-8")
    if _RUBRIC_START not in text or _RUBRIC_END not in text:
        raise ValueError(f"{path}에 {_RUBRIC_START} … {_RUBRIC_END} 구간이 없습니다")
    return text.split(_RUBRIC_START, 1)[1].split(_RUBRIC_END, 1)[0].strip()


def requirements_json(pair: GapPair) -> str:
    """judge에게 주는 공고 요구 역량."""
    return json.dumps(
        [r.model_dump() for r in pair.posting.requirements], ensure_ascii=False, indent=1
    )


def experiences_json(experiences: list[Experience]) -> str:
    """judge에게 주는 경험 DB 전체(원문 발췌 포함)."""
    return json.dumps([e.model_dump() for e in experiences], ensure_ascii=False, indent=1)


def judge_output(
    llm: LLMClient,
    pair: GapPair,
    experiences: list[Experience],
    analysis: GapAnalysis,
    rubric: str,
) -> RubricScores:
    """갭 분석 결과 1개를 judge 1회로 채점한다."""
    prompt = load_prompt(
        "shared/judge_gap.md",
        rubric=rubric,
        requirements_json=requirements_json(pair),
        experiences_json=experiences_json(experiences),
        gap_json=json.dumps(analysis.model_dump(), ensure_ascii=False, indent=1),
    )
    return llm.complete_json(prompt.system, prompt.user, RubricScores, max_tokens=JUDGE_MAX_TOKENS)


def summarize_judged(judged: list[JudgedOutput], total: int) -> SuiteResult:
    """judge 점수를 축별 평균·쌍별 평균으로 요약한다."""
    ok = [j for j in judged if j.scores is not None]
    metrics: dict[str, float | int | bool | None] = {
        "outputs": total,
        "judged": len(ok),
        "judge_errors": len(judged) - len(ok),
    }
    metrics |= aggregate_scores([j.scores.values() for j in ok if j.scores])
    mean_all = metrics["mean_overall"]
    metrics |= {
        "target": TARGET_MEAN,
        "passed": None if mean_all is None else mean_all >= TARGET_MEAN,
    }
    breakdown: dict[str, dict[str, float]] = {"쌍별 평균(5축, NA 제외)": {}}
    for p in dict.fromkeys(j.pair for j in ok):
        means = [m for j in ok if j.pair == p and j.scores and (m := j.scores.mean()) is not None]
        if means:
            breakdown["쌍별 평균(5축, NA 제외)"][p] = round(statistics.fmean(means), 3)
    failures: list[dict[str, Any]] = [
        {"item_id": j.item_id, "error": j.error} for j in judged if j.error
    ]
    low = [
        {
            "item_id": j.item_id,
            "axis": a,
            "score": getattr(j.scores, a).score,
            "note": getattr(j.scores, a).note,
        }
        for j in ok
        if j.scores
        for a in AXES
        if (s := getattr(j.scores, a).score) != NA and s <= 3
    ]
    return SuiteResult(
        suite="gap_judge",
        run_date=today_str(),
        metrics=metrics,
        breakdown=breakdown,
        failures=failures + low,
        notes=[
            "judge는 생성과 같은 모델이다(자기 출력 채점 편향 가능). 사람 채점과의 상관을 확인하기 "
            "전이라 **비보정 참고값**이다(파일럿은 사람 채점 3건이라 확인 불가).",
            "failures에는 judge 오류와 3점 이하 축(감점 이유)을 담았다.",
            "NA(해당 없는 축)는 평균에서 제외했고 축별 건수는 na_* 지표에 있다. 전체 평균은 "
            "항목별 평균(NA 제외)의 평균이다.",
            "루브릭은 data/eval/rubrics.md의 E6 구간이다. 결과를 본 뒤 바꾸지 않는다.",
        ],
    )


def run_gap_judge_suite(
    llm: LLMClient,
    outputs: list[RunOutcome],
    pairs: list[GapPair],
    experiences: list[Experience],
    rubric: str,
    *,
    out_dir: Path | None = None,
) -> SuiteResult:
    """성공한 실행 결과마다 judge 1회. 채점마다 `out_dir`에 중간 결과를 저장한다."""
    by_key = {p.key: p for p in pairs}
    judged: list[JudgedOutput] = []
    todo = [o for o in outputs if o.analysis is not None]
    for o in todo:
        rec = JudgedOutput(item_id=item_id(o.pair, o.run), pair=o.pair, run=o.run)
        try:
            assert o.analysis is not None
            rec.scores = judge_output(llm, by_key[o.pair], experiences, o.analysis, rubric)
        except LLMOutputError as exc:
            logger.error("judge 실패: %s (%s)", rec.item_id, exc)
            rec.error = str(exc)[:200]
        judged.append(rec)
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "gap_judge_items.json").write_text(
                json.dumps([j.model_dump() for j in judged], ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    result = summarize_judged(judged, len(outputs))
    usage = getattr(llm, "usage", None)
    result.config = {
        "rubric": "data/eval/rubrics.md",
        "judge_prompt": "prompts/shared/judge_gap.md",
        "items": [j.model_dump() for j in judged],
        **(
            {"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens}
            if usage
            else {}
        ),
    }
    result.run_date = today_str()
    return result
