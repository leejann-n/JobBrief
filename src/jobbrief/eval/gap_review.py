"""E6 사람 채점: 점검 시트 생성과 사람 점수 집계(LLM 호출 없음).

- 시트에는 judge 점수를 넣지 않는다(사람이 먼저 독립적으로 채점). 판정 근거를 확인할 수 있도록
  공고 요구 역량 목록, 경험 DB 전체(id·제목·유형·역할·기간·상황·행동·결과·원문 발췌),
  갭 분석 결과를 함께 담는다.
- 점수는 1~5 정수이거나 해당 없는 축은 `NA`(평균에서 제외, 축별 건수 보고)다.
- 표본은 쌍마다 성공한 실행 1개(시드 고정 무작위)다. 표본이 3개라 judge와의 상관은 구하지 않고
  축별 평균 절대 차이만 참고로 낸다.
"""

from __future__ import annotations

import csv
import random
import statistics
from pathlib import Path
from typing import Any

from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.eval.gap_consistency import GapPair, RunOutcome
from jobbrief.eval.gap_rubric import (
    AXES,
    AXIS_LABELS,
    NA,
    TARGET_MEAN,
    Score,
    aggregate_scores,
    item_id,
    item_mean,
    parse_score,
)
from jobbrief.schemas.brief import GapAnalysis
from jobbrief.schemas.experience import Experience

SEED = 20261215
HUMAN_COLUMNS = [f"human_{a}" for a in AXES] + ["human_note"]
COLUMNS = ["item_id", "posting", "requirements", "experience_db", "gap_result", *HUMAN_COLUMNS]


def sample_for_review(outcomes: list[RunOutcome], *, seed: int = SEED) -> list[RunOutcome]:
    """쌍마다 성공한 실행 1개를 시드 고정으로 뽑는다(같은 입력이면 같은 결과)."""
    rng = random.Random(seed)
    out = []
    for key in sorted({o.pair for o in outcomes}):  # 입력 순서와 무관하게 같은 결과
        ok = sorted((o for o in outcomes if o.pair == key and o.analysis), key=lambda o: o.run)
        if ok:
            out.append(rng.choice(ok))
    return out


def format_requirements(pair: GapPair) -> str:
    """공고 요구 역량 목록(이름, 필수/우대, 분류, 공고 원문 근거)."""
    return "\n".join(
        f"- {r.name} | {'필수' if r.required else '우대'} | {r.category} "
        f"| 공고 원문: {r.evidence_text}"
        for r in pair.posting.requirements
    )


def format_experiences(experiences: list[Experience]) -> str:
    """경험 DB 전체: id, 제목, 유형·역할·기간, 상황, 행동, 결과, 원문 발췌."""
    blocks = []
    for e in experiences:
        blocks.append(
            f"[{e.id}] {e.title}\n"
            f"  유형: {e.type} | 역할: {e.role or '(없음)'} | 기간: {e.period or '(없음)'}\n"
            f"  상황: {e.situation or '(없음)'}\n"
            f"  행동: {'; '.join(e.actions) or '(없음)'}\n"
            f"  결과: {'; '.join(e.results) or '(없음)'}\n"
            f"  원문 발췌: {e.source_excerpt}"
        )
    return "\n\n".join(blocks)


def format_gap(analysis: GapAnalysis) -> str:
    """갭 분석 결과(요건별 판정·근거 ID·이유·보완 방법과 적합도 요약)."""
    lines = []
    for g in analysis.gaps:
        ids = ", ".join(g.evidence_experience_ids) or "-"
        lines.append(
            f"- {g.requirement} → {g.strength} | 근거: {ids}\n"
            f"    이유: {g.reasoning}\n    보완: {g.suggestion or '-'}"
        )
    return "\n".join(lines) + f"\n\n적합도 요약: {analysis.fit_summary}"


def write_review_sheet(
    path: Path,
    sample: list[RunOutcome],
    pairs: list[GapPair],
    experiences: list[Experience],
) -> bool:
    """사람 채점 시트(CSV, Excel용 BOM). 이미 있으면 사람 입력을 지키려고 덮어쓰지 않는다."""
    if path.exists():
        return False
    by_key = {p.key: p for p in pairs}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        for o in sample:
            assert o.analysis is not None
            pair = by_key[o.pair]
            writer.writerow(
                {
                    "item_id": item_id(o.pair, o.run),
                    "posting": f"{pair.posting.company_name} / {pair.posting.job_title}",
                    "requirements": format_requirements(pair),
                    "experience_db": format_experiences(experiences),
                    "gap_result": format_gap(o.analysis),
                    **{c: "" for c in HUMAN_COLUMNS},
                }
            )
    return True


def evaluate_review(path: Path, judge_items: list[dict[str, Any]] | None = None) -> SuiteResult:
    """채워진 시트에서 사람 점수를 집계한다. 5축이 모두 빈 행은 건너뛴다(일부만 채우면 오류)."""
    with path.open(newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    scored: list[tuple[str, dict[str, Score]]] = []
    for r in rows:
        cells = {a: (r.get(f"human_{a}") or "").strip() for a in AXES}
        if not any(cells.values()):
            continue
        if not all(cells.values()):
            raise ValueError(f"{r['item_id']}: 5개 축을 모두 채워야 합니다(해당 없으면 NA)")
        try:
            parsed = {a: parse_score(v) for a, v in cells.items()}
        except ValueError as exc:
            raise ValueError(f"{r['item_id']}: 점수는 1~5 정수 또는 NA여야 합니다") from exc
        scored.append((r["item_id"], parsed))
    metrics: dict[str, float | int | bool | None] = {
        "sheet_rows": len(rows),
        "human_items": len(scored),
    }
    metrics |= aggregate_scores([s for _, s in scored])
    mean_all = metrics["mean_overall"]
    metrics |= {
        "target": TARGET_MEAN,
        "passed": None if mean_all is None else mean_all >= TARGET_MEAN,
    }
    judge_by_id = {j["item_id"]: j["scores"] for j in (judge_items or []) if j.get("scores")}
    paired = [(i, s, judge_by_id[i]) for i, s in scored if i in judge_by_id]
    for a in AXES:  # 두 점수가 모두 숫자인 축만 비교한다(NA는 제외)
        diffs = [
            abs(s[a] - j[a]["score"]) for _, s, j in paired if s[a] != NA and j[a]["score"] != NA
        ]
        metrics[f"judge_mean_abs_diff_{a}"] = round(statistics.fmean(diffs), 3) if diffs else None
    metrics["judge_compared_items"] = len(paired)
    item_means = {i: m for i, s in scored if (m := item_mean(s)) is not None}
    return SuiteResult(
        suite="gap_review",
        run_date=today_str(),
        metrics=metrics,
        breakdown={"항목별 평균(5축, NA 제외)": {i: round(m, 2) for i, m in item_means.items()}},
        config={"sheet": path.name, "seed": SEED, "axes": AXIS_LABELS},
        notes=[
            f"사람 채점 {len(scored)}건이라 judge와의 상관은 구하지 않았다. "
            "judge_mean_abs_diff_*는 같은 항목에서 두 점수의 평균 절대 차이(참고용)다.",
            "표본은 쌍마다 실행 1개(시드 고정)이며 이력서는 1종이다.",
            "NA(해당 없는 축)는 평균에서 제외했고 축별 건수는 na_* 지표에 있다.",
        ],
    )
