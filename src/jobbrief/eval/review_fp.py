"""E7 유형 오탐 사후 탐색 분석(LLM 호출 없음). 사전 등록이 아니며 라벨러는 정답표를 본 비블라인드다.

입력: 오탐 케이스 CSV(`fp_cases_*.csv`, 사람이 `human_label`을 채움)와 judge 결과 JSON.

- 행(지적) 단위 라벨 집계와, 쌍(초안, 유형) 단위 대표 원인 집계(우선순위 absent > misclass >
  weak, 세 라벨이 하나도 없으면 other)를 다시 센다. 라벨 기준은 `docs/EVAL_LOG.md`에 라벨링 전에
  기록했다.
- **정답표 규칙 적용 누락의 정정**: f4의 "지원 동기가 앞에 없음(구조)" 지적은 `scoring_rules`상
  파생(derived)이라 오탐이 아니다. 집계 코드는 f4 파생 규칙을 judge의 `no_motivation` 등 분류에만
  적용했고, 같은 지적을 `not_front_loaded`로 분류한 경우(fp-33)는 놓쳤다. 정정값은 원래 결과를
  고치지 않고 여기서 따로 낸다. 쌍은 사전 등록한 33쌍을 그대로 두고(분모 유지) 분자에서만 뺀다.
  근거: 규칙 문구가 "오탐으로 세지 않고 derived로 별도 표기"이고, `false_alarm_target_basis`가
  33쌍을 고정하며, f4의 다른 파생 지적도 분모를 줄이지 않고 처리했다. 분모에서도 빼는 경우는
  참고값으로 함께 낸다.
- fp-32·fp-48(f3·m2의 off_intent)은 규칙 문구와 정확히 맞지 않아 정정하지 않는다. 사후 분석에만
  기록한다.
"""

from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path
from typing import Any

from jobbrief.eval.common import SuiteResult, today_str

LABELS = ("absent", "misclass", "weak", "other")
PRIORITY = ("absent", "misclass", "weak")  # 쌍의 대표 원인 우선순위. 없으면 other
TARGET_FALSE_ALARM = 0.20
# 정답표 규칙 적용 누락의 정정 대상: 케이스 → (초안, 유형, 근거)
RULE_FIXES: dict[str, tuple[str, str, str]] = {
    "fp-33": (
        "f4",
        "not_front_loaded",
        "scoring_rules f4: '지원 동기가 앞에 없음(구조)'는 off_intent 파생(derived)",
    ),
}
# 정정하지 않고 사후 분석에만 기록하는 케이스(규칙 문구와 정확히 맞지 않음)
NOT_FIXED = {
    "fp-32": "f3 off_intent: 사람 라벨 other(실제 흠 no_company_link를 문항 의도 축으로 표현)",
    "fp-48": "m2 off_intent: 사람 라벨 other(no_company_link와 포부 막연을 문항 의도 축으로 표현)",
}
# 사용자가 직접 센 값(코드로 다시 세어 대조한다)
USER_REPORTED = {
    "rows": {"absent": 0, "misclass": 3, "weak": 42, "other": 3},
    "pairs": {"absent": 0, "misclass": 2, "weak": 13, "other": 3},
}


def read_cases(path: Path) -> list[dict[str, str]]:
    """CSV를 읽는다. 라벨이 비었거나 정해진 값이 아니면 ValueError."""
    with path.open(newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        if r["human_label"] not in LABELS:
            raise ValueError(f"{r['case_id']}: human_label은 {LABELS} 중 하나여야 합니다")
    return rows


def pair_label(labels: set[str]) -> str:
    """쌍의 대표 원인: absent > misclass > weak, 셋 다 없으면 other."""
    return next((x for x in PRIORITY if x in labels), "other")


def _counts(values: list[str]) -> dict[str, int]:
    c = Counter(values)
    return {label: c.get(label, 0) for label in LABELS}


def analyze(rows: list[dict[str, str]], judge_metrics: dict[str, Any], source: str) -> SuiteResult:
    """라벨 집계와 규칙 적용 정정값을 계산한다."""
    by_case = {r["case_id"]: r for r in rows}
    for case_id, (draft, flaw, _) in RULE_FIXES.items():
        r = by_case.get(case_id)
        if r is None or (r["draft_id"], r["flaw_type"]) != (draft, flaw):
            raise ValueError(f"{case_id}: 정정 대상이 CSV와 맞지 않습니다")
    pairs: dict[tuple[str, str], list[dict[str, str]]] = {}
    for r in rows:
        pairs.setdefault((r["draft_id"], r["flaw_type"]), []).append(r)
    row_counts = _counts([r["human_label"] for r in rows])
    pair_labels = {k: pair_label({r["human_label"] for r in v}) for k, v in pairs.items()}
    pair_counts = _counts(list(pair_labels.values()))
    matches = row_counts == USER_REPORTED["rows"] and pair_counts == USER_REPORTED["pairs"]

    removed = [k for k, v in pairs.items() if all(r["case_id"] in RULE_FIXES for r in v)]
    original_pairs = int(judge_metrics["false_alarm_pairs"])
    clean_pairs = int(judge_metrics["clean_pairs"])
    if len(pairs) != original_pairs:
        raise ValueError(f"CSV 쌍 수 {len(pairs)} != judge 오탐 쌍 수 {original_pairs}")
    corrected = original_pairs - len(removed)
    rate_corrected = round(corrected / clean_pairs, 4)
    rate_excl_denominator = round(corrected / (clean_pairs - len(removed)), 4)
    metrics: dict[str, float | int | bool | None] = {
        "rows_total": len(rows),
        **{f"rows_{k}": v for k, v in row_counts.items()},
        "pairs_total": len(pairs),
        **{f"pairs_{k}": v for k, v in pair_counts.items()},
        "matches_user_reported": matches,
        "absent_claims": row_counts["absent"],
        "false_alarm_pairs_original": original_pairs,
        "false_alarm_rate_original": judge_metrics["false_alarm_rate"],
        "rule_fix_pairs_removed": len(removed),
        "false_alarm_pairs_corrected": corrected,
        "clean_pairs": clean_pairs,
        "false_alarm_rate_corrected": rate_corrected,
        "false_alarm_rate_corrected_denominator_excluded": rate_excl_denominator,
        "false_alarm_target": TARGET_FALSE_ALARM,
        "passed_corrected": rate_corrected <= TARGET_FALSE_ALARM,
    }
    flaw_pairs: dict[str, float] = {}
    for (_, flaw), _label in pair_labels.items():
        flaw_pairs[flaw] = flaw_pairs.get(flaw, 0) + 1
    return SuiteResult(
        suite="review_fp",
        run_date=today_str(),
        metrics=metrics,
        breakdown={
            "행 단위 라벨": {k: float(v) for k, v in row_counts.items()},
            "쌍 단위 대표 원인(원래 오탐 18쌍)": {k: float(v) for k, v in pair_counts.items()},
            "유형별 오탐 쌍 수(원래)": flaw_pairs,
        },
        failures=[
            {"case_id": r["case_id"], "label": r["human_label"], "note": r["human_note"]}
            for r in rows
            if r["human_label"] != "weak"
        ],
        config={
            "source_csv": source,
            "user_reported": USER_REPORTED,
            "rule_fixes": {k: v[2] for k, v in RULE_FIXES.items()},
            "removed_pairs": [list(k) for k in removed],
            "not_fixed": NOT_FIXED,
            "pair_labels": {f"{d}/{f}": lab for (d, f), lab in pair_labels.items()},
        },
        notes=[
            "**사후 탐색 분석(사전 등록 아님, 비블라인드)**: 라벨러가 정답표를 이미 봤다. "
            "사전 등록 판정(유형 오탐률 ≤ 0.20 미통과)을 바꾸지 않는다.",
            "false_alarm_rate_corrected는 정답표 규칙 적용 누락(fp-33, f4 파생)을 정정한 값이다. "
            "분모는 사전 등록한 33쌍을 유지하고 분자에서만 뺐다. 분모에서도 뺀 값은 참고용이다. "
            "원래 결과 파일(review_judge.json)은 수정하지 않았다.",
            "fp-32·fp-48(f3·m2 off_intent)은 규칙 문구와 정확히 맞지 않아 정정하지 않았다.",
            "absent_claims = 첨삭이 있는 요소를 없다고 잘못 주장한 행 수(사람 라벨 기준).",
        ],
    )
