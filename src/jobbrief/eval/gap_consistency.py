"""E6 갭 분석 판정 일관성: 같은 (공고, 이력서, 회사 맥락)으로 `analyze_gap`을 N회 실행한다.

요건별 strength 일치율을 잰다.

- 입력은 고정이다(`data/eval/gap_pilot/`). 공고 파싱·리스크 분석의 변동은 이 평가에 섞지 않는다.
- 요건 이름이 공고에서 와서 실행 간에 같으므로 별도의 이름 묶기(사전)가 필요 없다.
- 요건 하나의 일치율 = 가장 많이 나온 값의 횟수 ÷ 성공한 실행 수. 어떤 실행에서 항목이 빠졌으면
  "missing"이라는 값으로 센다(요건 목록이 흔들리는 것도 불일치).
- 최종 strength(코드의 근거 ID 보정 후)와 모델 원응답(raw)을 함께 저장해 불일치의 출처를 가른다.
- 목표 ≥ 0.9는 결과를 보기 전에 정했다. 못 미쳐도 규칙을 바꾸지 않고 불일치 요건을 정리한다.
"""

from __future__ import annotations

import json
import logging
import statistics
import time
from collections import Counter
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from jobbrief.analysis.experience import ExperienceStore
from jobbrief.analysis.gap import analyze_gap
from jobbrief.analysis.posting import normalize_skill_name, skill_key
from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.llm.client import LLMClient
from jobbrief.schemas.brief import GapAnalysis
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.posting import PostingAnalysis

logger = logging.getLogger(__name__)

TARGET_AGREEMENT = 0.9
DEFAULT_N = 5
PAIR_KEYS = ("posting_a", "posting_c_hyundai", "posting_b")
MISSING = "missing"


class GapPair(BaseModel):
    """고정된 평가 입력 하나: 공고, 회사 맥락(스냅샷·리스크 요약 문자열)."""

    key: str
    posting: PostingAnalysis
    company_context: str
    source: dict[str, Any] = Field(default_factory=dict)


class RunOutcome(BaseModel):
    """`analyze_gap` 1회 실행 결과(실패하면 `error`)."""

    pair: str
    run: int  # 1부터
    final: dict[str, str] = Field(default_factory=dict)  # 요건 → 최종 strength
    raw: dict[str, str] = Field(default_factory=dict)  # 요건 → 모델 원응답 strength
    analysis: GapAnalysis | None = None
    error: str | None = None
    seconds: float = 0.0
    usage: dict[str, int] = Field(default_factory=dict)


def load_pairs(inputs_dir: Path, keys: tuple[str, ...] = PAIR_KEYS) -> list[GapPair]:
    """`{inputs_dir}/{key}.json`에서 고정 입력을 읽는다."""
    pairs = []
    for key in keys:
        data = json.loads((inputs_dir / f"{key}.json").read_text(encoding="utf-8"))
        pairs.append(
            GapPair(
                key=key,
                posting=PostingAnalysis.model_validate(data["posting"]),
                company_context=data["company_context"],
                source=data.get("source", {}),
            )
        )
    return pairs


def load_experiences(inputs_dir: Path) -> list[Experience]:
    """고정 입력 폴더의 가짜 이력서(경험 DB)."""
    return ExperienceStore(inputs_dir / "experiences.json").load()


class RecordingLLM:
    """`complete_json`이 돌려준 갭 응답(모델 원응답)을 기록하는 래퍼(제품 코드는 그대로)."""

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner
        self.gap_responses: list[Any] = []

    @property
    def usage(self) -> Any:
        """내부 클라이언트의 사용량 카운터."""
        return getattr(self._inner, "usage", None)

    def complete(self, system: str, user: str, **kw: Any) -> str:
        """텍스트 응답을 그대로 위임한다."""
        return self._inner.complete(system, user, **kw)

    def complete_json(self, system: str, user: str, schema: Any, **kw: Any) -> Any:
        """위임하고, 갭 응답(`gaps`·`fit_summary`)이면 기록한다."""
        result = self._inner.complete_json(system, user, schema, **kw)
        if hasattr(result, "gaps") and hasattr(result, "fit_summary"):
            self.gap_responses.append(result)
        return result


def _raw_strengths(pair: GapPair, responses: list[Any]) -> dict[str, str]:
    """기록된 원응답에서 요건별 첫 strength(재요청 응답은 빠진 요건만 채운다)."""
    by_key = {skill_key(normalize_skill_name(r.name)): r.name for r in pair.posting.requirements}
    raw: dict[str, str] = {}
    for response in responses:
        for item in response.gaps:
            name = by_key.get(skill_key(normalize_skill_name(item.requirement)))
            if name is not None and name not in raw:
                raw[name] = item.strength
    return raw


def run_once(llm: LLMClient, pair: GapPair, experiences: list[Experience], run: int) -> RunOutcome:
    """`analyze_gap` 1회. 예외는 `error`로 기록하고 삼키지 않는다(집계에서 실패로 센다)."""
    rec = RecordingLLM(llm)
    before = rec.usage.snapshot() if rec.usage is not None else {}
    started = time.perf_counter()
    out = RunOutcome(pair=pair.key, run=run)
    try:
        analysis = analyze_gap(pair.posting, experiences, pair.company_context, llm=rec)
        out.analysis = analysis
        out.final = {g.requirement: g.strength for g in analysis.gaps}
    except Exception as exc:
        logger.exception("갭 분석 실패: %s #%d", pair.key, run)
        out.error = f"{type(exc).__name__}: {exc}"[:300]
    out.raw = _raw_strengths(pair, rec.gap_responses)
    out.seconds = round(time.perf_counter() - started, 2)
    if rec.usage is not None:
        after = rec.usage.snapshot()
        out.usage = {k: after[k] - before.get(k, 0) for k in after}
    return out


def _agreement(votes: Counter[str], total: int) -> float:
    return max(votes.values()) / total


def summarize(outcomes: list[RunOutcome], pairs: list[GapPair], n: int) -> SuiteResult:
    """실행 결과를 일치율 지표·쌍별 표·불일치 요건 목록으로 요약한다."""
    per_pair: dict[str, dict[str, float]] = {"final": {}, "raw": {}}
    pair_rates: dict[str, dict[str, float]] = {"final": {}, "raw": {}}  # 반올림 전(평균용)
    fully = {"final": 0, "raw": 0}
    n_req = missing = corrections = 0
    failures: list[dict[str, Any]] = []
    for pair in pairs:
        ok = [o for o in outcomes if o.pair == pair.key and o.error is None]
        names = [r.name for r in pair.posting.requirements]
        if len(ok) < 2:
            continue
        for field in ("final", "raw"):
            rates = []
            for name in names:
                votes = Counter(getattr(o, field).get(name, MISSING) for o in ok)
                rate = _agreement(votes, len(ok))
                rates.append(rate)
                fully[field] += rate == 1.0
                if field == "final" and rate < 1.0:
                    raw_votes = Counter(o.raw.get(name, MISSING) for o in ok)
                    failures.append(
                        {
                            "pair": pair.key,
                            "requirement": name,
                            "final_votes": dict(votes),
                            "raw_votes": dict(raw_votes),
                        }
                    )
            pair_rates[field][pair.key] = statistics.fmean(rates)
            per_pair[field][pair.key] = round(pair_rates[field][pair.key], 3)  # 표시용
        n_req += len(names)
        missing += sum(o.final.get(name, MISSING) == MISSING for o in ok for name in names)
        corrections += sum(
            o.raw.get(name) not in (None, o.final.get(name)) for o in ok for name in names
        )
    for o in outcomes:
        if o.error is not None:
            failures.append({"pair": o.pair, "run": o.run, "error": o.error})
    cons = {f: _mean(list(pair_rates[f].values())) for f in ("final", "raw")}
    metrics: dict[str, float | int | bool | None] = {
        "n_per_pair": n,
        "pairs": len(pairs),
        "runs": len(outcomes),
        "runs_failed": sum(o.error is not None for o in outcomes),
        "requirements_total": n_req,
        "consistency": cons["final"],
        "raw_consistency": cons["raw"],
        "fully_agree_ratio": fully["final"] / n_req if n_req else None,
        "raw_fully_agree_ratio": fully["raw"] / n_req if n_req else None,
        "missing_requirement_runs": missing,
        "code_corrections": corrections,
        "target": TARGET_AGREEMENT,
        "passed": None if cons["final"] is None else cons["final"] >= TARGET_AGREEMENT,
    }
    totals = Counter(s for o in outcomes if o.error is None for s in o.final.values())
    for key in ("input_tokens", "output_tokens"):
        metrics[f"total_{key}"] = sum(o.usage.get(key, 0) for o in outcomes)
    return SuiteResult(
        suite="gap_consistency",
        run_date=today_str(),
        metrics=metrics,
        breakdown={
            "쌍별 일치율(최종)": per_pair["final"],
            "쌍별 일치율(원응답 raw)": per_pair["raw"],
            "최종 strength 분포(전체 실행)": {k: float(v) for k, v in sorted(totals.items())},
        },
        failures=failures,
        notes=_notes(n),
    )


def _mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 4) if values else None


def _notes(n: int) -> list[str]:
    return [
        f"고정 입력(data/eval/gap_pilot, 가짜 공고 3건 × 가짜 이력서 1종), 쌍당 N={n}회. "
        "공고 파싱·리스크 분석의 변동은 제외하고 analyze_gap 호출만 반복했다.",
        "일치율 = 최빈 strength 횟수 ÷ 성공한 실행 수. 항목이 빠진 실행은 'missing' 값으로 센다.",
        "raw는 모델 원응답, 최종은 근거 ID 보정(근거 없으면 none) 이후 값이다. "
        "code_corrections는 보정으로 값이 바뀐 (요건, 실행) 수다.",
        "목표 일치율 0.9는 결과를 보기 전에 정했다. 못 미쳐도 규칙을 바꾸지 않는다.",
        "이력서가 1종이라 이력서 일반화는 볼 수 없다. 파일럿 결과다.",
    ]


def run_gap_consistency_suite(
    llm: LLMClient,
    pairs: list[GapPair],
    experiences: list[Experience],
    *,
    n: int = DEFAULT_N,
    out_dir: Path | None = None,
) -> tuple[SuiteResult, list[RunOutcome]]:
    """쌍을 번갈아 N회씩 실행한다. 실행마다 `out_dir`에 중간 결과를 저장한다(중단 대비)."""
    outcomes: list[RunOutcome] = []
    for run in range(1, n + 1):
        for pair in pairs:
            logger.info("E6 일관성 %s #%d/%d", pair.key, run, n)
            outcomes.append(run_once(llm, pair, experiences, run))
            if out_dir is not None:
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / "gap_consistency_runs.json").write_text(
                    json.dumps([o.model_dump() for o in outcomes], ensure_ascii=False, indent=2)
                    + "\n",
                    encoding="utf-8",
                )
    result = summarize(outcomes, pairs, n)
    result.config = {
        "n_per_pair": n,
        "pairs": [{"key": p.key, "source": p.source} for p in pairs],
        "experiences": [e.id for e in experiences],
    }
    return result, outcomes
