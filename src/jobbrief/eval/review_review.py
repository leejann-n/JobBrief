"""E7 사람 채점 집계(LLM 호출 없음): 시트 → 루브릭 점수, 부당 지적, judge 비교.

- 시트의 초안·첨삭 칸이 저장된 첨삭 출력과 같은지 먼저 확인한다(판정 칸 외 내용이 바뀌지 않았는지).
- 점수는 1~5 정수 또는 `NA`다. 5축을 일부만 채우면 오류다.
- `human_invalid_findings`는 사실과 다르거나 초안에 없는 내용을 지적한 항목의 id다.
  기타 지적(judge가 분류) 중 부당 비율을 참고 수치로 낸다(목표 없음).
- 사람 채점자는 정답표를 이미 봤으므로 비블라인드다. 표본 3개라 judge와의 상관은 구하지 않는다.
"""

from __future__ import annotations

import csv
import statistics
from pathlib import Path
from typing import Any

from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.eval.gap_rubric import NA, Score, item_mean, parse_score
from jobbrief.eval.review_judge import TARGET_MEAN, aggregate_rubric
from jobbrief.eval.review_pilot import ReviewOutcome, load_key, load_specs, read_draft
from jobbrief.eval.review_sheet import AXES, AXIS_LABELS, format_review


def _parse_ids(text: str) -> list[str]:
    return [t.strip() for t in text.replace(";", ",").split(",") if t.strip()]


def evaluate_review_sheet(
    sheet: Path,
    outputs: dict[str, Any],
    judge_items: list[dict[str, Any]],
    pilot_dir: Path,
) -> SuiteResult:
    """채워진 시트를 집계한다. 매핑은 `outputs["sheet_map"]`(item_id → 초안 id)."""
    with sheet.open(newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    sheet_map: dict[str, str] = outputs["sheet_map"]
    specs = {s.id: s for s in load_specs(load_key(pilot_dir))}
    outcomes = {o["draft_id"]: ReviewOutcome.model_validate(o) for o in outputs["outcomes"]}
    judge_by_draft = {j["draft_id"]: j for j in judge_items}
    scored: dict[str, dict[str, Score]] = {}
    invalid: dict[str, list[str]] = {}
    failures: list[dict[str, Any]] = []
    for r in rows:
        item, draft_id = r["item_id"], sheet_map[r["item_id"]]
        review = outcomes[draft_id].review
        assert review is not None
        if r["draft"].strip() != read_draft(pilot_dir, specs[draft_id]).strip():
            failures.append({"item_id": item, "mismatch": "draft"})
        if r["review"] != format_review(review):
            failures.append({"item_id": item, "mismatch": "review"})
        cells = {a: (r.get(f"human_{a}") or "").strip() for a in AXES}
        if not any(cells.values()):
            continue
        if not all(cells.values()):
            raise ValueError(f"{item}: 5개 축을 모두 채워야 합니다(해당 없으면 NA)")
        try:
            scored[item] = {a: parse_score(v) for a, v in cells.items()}
        except ValueError as exc:
            raise ValueError(f"{item}: 점수는 1~5 정수 또는 NA여야 합니다") from exc
        invalid[item] = _parse_ids(r.get("human_invalid_findings") or "")
    metrics: dict[str, float | int | bool | None] = {
        "sheet_rows": len(rows),
        "human_items": len(scored),
        "sheet_matches_outputs": not failures,
    }
    rubric = aggregate_rubric(list(scored.values()))
    metrics |= rubric
    mean_all = rubric["mean_overall"]
    metrics |= {
        "target": TARGET_MEAN,
        "passed": None if mean_all is None else mean_all >= TARGET_MEAN,
    }
    metrics["human_invalid_findings"] = sum(len(v) for v in invalid.values())
    # 기타 지적(judge가 분류) 중 사람이 부당하다고 한 비율. 표본 3개 초안의 기타 지적만 해당한다.
    other = {
        item: judge_by_draft[d]["detection"]["other_findings"]
        for item, d in sheet_map.items()
        if item in scored and judge_by_draft.get(d, {}).get("detection")
    }
    other_n = sum(len(v) for v in other.values())
    bad_n = sum(len(set(invalid[i]) & set(v)) for i, v in other.items())
    metrics |= {
        "other_findings_in_sample": other_n,
        "other_findings_invalid": bad_n,
        "other_findings_invalid_rate": round(bad_n / other_n, 4) if other_n else None,
    }
    # judge와 비교(같은 초안): 축별 평균 절대 차이와 항목 평균
    pairs = []
    for item, scores in scored.items():
        j = judge_by_draft.get(sheet_map[item], {}).get("scores")
        if j:
            pairs.append((item, scores, {a: j[a]["score"] for a in AXES}))
    for a in AXES:
        diffs = [abs(h[a] - jd[a]) for _, h, jd in pairs if h[a] != NA and jd[a] != NA]
        metrics[f"judge_mean_abs_diff_{a}"] = round(statistics.fmean(diffs), 3) if diffs else None
    metrics["judge_compared_items"] = len(pairs)
    human_means = {i: m for i, s in scored.items() if (m := item_mean(s)) is not None}
    judge_means = {i: m for i, _, jd in pairs if (m := item_mean(jd)) is not None}
    return SuiteResult(
        suite="review_review",
        run_date=today_str(),
        metrics=metrics,
        breakdown={
            "사람 항목 평균(5축, NA 제외)": {i: round(m, 2) for i, m in human_means.items()},
            "judge 항목 평균(같은 초안)": {i: round(m, 2) for i, m in judge_means.items()},
        },
        failures=failures,
        config={
            "sheet": sheet.name,
            "sheet_map": {i: sheet_map[i] for i in scored},
            "axes": AXIS_LABELS,
            "human_scores": scored,
            "human_invalid_ids": invalid,
            "other_finding_ids": other,
        },
        notes=[
            "**사람 채점은 비블라인드다.** 채점자가 실행 전에 정답표를 봤고, 사람 점수는 "
            "정답표를 아는 상태의 채점이다. judge와 독립된 증거로 쓰지 않는다.",
            f"사람 채점 {len(scored)}건(좋은 초안 1·흠 1개 1·흠 2개 1)이라 judge와의 상관은 구하지 "
            "않았다. judge_mean_abs_diff_*는 같은 초안에서 두 점수의 평균 절대 차이(참고용)다.",
            "기타 지적 부당 비율은 표본 3개 초안에 있는 기타 지적만 센 참고 수치다(목표 없음).",
        ],
    )
