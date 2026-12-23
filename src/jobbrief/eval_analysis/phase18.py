"""Phase 18 사전 등록(`docs/EVALUATION.md` J-3·J-4) 판정 계산. LLM 호출 없음.

입력은 `eval.risk_verify.PairedItem`을 dict로 바꾼 항목 목록(회차별). 규칙의 문장·숫자는 사전
등록 그대로이며 여기서 바꾸지 않는다. 계산 정의는 사전 등록 J-3의 "용어"를 따른다.
"""

from __future__ import annotations

import csv
import random
from collections.abc import Mapping, Sequence
from math import comb
from pathlib import Path
from statistics import median
from typing import Any

from jobbrief.eval_analysis.stats import wilson_interval

SAMPLE_SEED = 20261223
MAX_SAMPLE = 30
TARGET = 0.93  # S1 (Phase 14에서 정한 목표선, 바꾸지 않는다)
S1_MIN_RUNS = 3
S2_ALPHA = 0.05
G1_POOLED = 0.10
G1_PER_RUN = 0.15
G2_MEDIAN_REDUCTION = 0.30
G3_MAX_WORSENED = 3
S3_MIN_HUMAN = 0.90
S3_MAX_GAP = 0.10
HUMAN_CODES = {
    "1": "supported",
    "2": "partially_supported",
    "3": "unsupported",
    "supported": "supported",
    "partially_supported": "partially_supported",
    "unsupported": "unsupported",
}

Item = Mapping[str, Any]


def _verdict(arm: Item | None) -> str | None:
    return None if arm is None else arm.get("verdict")


def run_stats(items: Sequence[Item]) -> dict[str, Any]:
    """회차 1개의 A·B strict와 항목 수. strict = supported / 판정이 있는 남은 항목."""
    kept = [i for i in items if i["action"] != "dropped"]
    a_judged = [i for i in items if _verdict(i["a"]) is not None]
    b_judged = [i for i in kept if _verdict(i["b"]) is not None]
    sup_a = sum(_verdict(i["a"]) == "supported" for i in a_judged)
    sup_b = sum(_verdict(i["b"]) == "supported" for i in b_judged)
    n = len(items)
    return {
        "items": n,
        "kept": len(kept),
        "dropped": n - len(kept),
        "trimmed": sum(i["action"] == "trimmed" for i in items),
        "judged_a": len(a_judged),
        "judged_b": len(b_judged),
        "supported_a": sup_a,
        "supported_b": sup_b,
        "strict_a": sup_a / len(a_judged) if a_judged else None,
        "strict_b": sup_b / len(b_judged) if b_judged else None,
        "conservative_b": sup_b / n if n else None,  # 삭제를 실패로 센다(분모 = 원래 항목)
        "judge_errors": sum(_verdict(i["a"]) is None for i in items)
        + sum(_verdict(i["b"]) is None for i in kept),
    }


def sign_test_one_sided(improved: int, worsened: int) -> float:
    """개선 > 악화인지의 일방 정확 부호검정 p값(동률 제외). 불일치가 없으면 1.0."""
    n = improved + worsened
    if n == 0:
        return 1.0
    return sum(comb(n, k) for k in range(improved, n + 1)) / 2**n


def paired_counts(runs: Sequence[Sequence[Item]]) -> dict[str, int]:
    """A·B 양쪽에 남고 판정이 있는 항목의 개선·악화·동일 수(4회 합산)."""
    improved = worsened = same = 0
    for items in runs:
        for i in items:
            if i["action"] == "dropped":
                continue
            va, vb = _verdict(i["a"]), _verdict(i["b"])
            if va is None or vb is None:
                continue
            a_sup, b_sup = va == "supported", vb == "supported"
            if b_sup and not a_sup:
                improved += 1
            elif a_sup and not b_sup:
                worsened += 1
            else:
                same += 1
    return {"improved": improved, "worsened": worsened, "same": same}


def reduction_rates(runs: Sequence[Sequence[Item]]) -> list[float]:
    """바뀐(trimmed) 항목의 설명 길이 감소율 = 1 − (B 글자 수 / A 글자 수)."""
    rates = []
    for items in runs:
        for i in items:
            if i["action"] == "trimmed" and i["b_description"] is not None:
                rates.append(1 - len(i["b_description"]) / max(1, len(i["a_description"])))
    return rates


def select_audit_sample(
    runs: Sequence[Sequence[Item]], *, max_items: int = MAX_SAMPLE, seed: int = SAMPLE_SEED
) -> list[tuple[int, str]]:
    """사람 표본(J-4): B 항목 중 바뀐 항목 우선, 남는 자리는 바꾸지 않은 항목. 시드로 뽑고 섞는다.

    반환: [(회차 번호(0부터), item_id)] 시트 순서. B가 없는(제거된)·B 판정이 없는 항목은 뺀다.
    """
    changed: list[tuple[int, str]] = []
    unchanged: list[tuple[int, str]] = []
    for r, items in enumerate(runs):
        for i in items:
            if i["action"] == "dropped" or _verdict(i["b"]) is None:
                continue
            (changed if i["action"] == "trimmed" else unchanged).append((r, str(i["item_id"])))
    rng = random.Random(seed)
    rng.shuffle(changed)
    rng.shuffle(unchanged)
    picked = [*changed[:max_items], *unchanged[: max(0, max_items - len(changed))]]
    rng.shuffle(picked)
    return picked


def read_human_sheet(path: Path) -> dict[tuple[int, str], str]:
    """ID 시트에서 사람 판정(1·2·3 또는 영문 라벨)을 읽는다. 빈 칸은 빼고 모르는 값은 예외."""
    out: dict[tuple[int, str], str] = {}
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            raw = (row.get("human_verdict") or "").strip().lower()
            if not raw:
                continue
            if raw not in HUMAN_CODES:
                raise ValueError(f"{row.get('sheet_id')}: 알 수 없는 판정 {raw!r}")
            out[(int(row["run"]), row["item_id"])] = HUMAN_CODES[raw]
    return out


def s3(runs: Sequence[Sequence[Item]], human: Mapping[tuple[int, str], str]) -> dict[str, Any]:
    """S3: 사람 strict ≥ 0.90이고 같은 항목의 judge strict − 사람 strict ≤ 0.10."""
    by_key = {(r, str(i["item_id"])): i for r, items in enumerate(runs) for i in items}
    keys = [k for k in human if k in by_key and _verdict(by_key[k]["b"]) is not None]
    n = len(keys)
    if n == 0:
        return {"n": 0, "met": None}
    h_sup = sum(human[k] == "supported" for k in keys)
    j_sup = sum(_verdict(by_key[k]["b"]) == "supported" for k in keys)
    human_strict, judge_strict = h_sup / n, j_sup / n
    low, high = wilson_interval(h_sup, n)
    return {
        "n": n,
        "human_strict": human_strict,
        "judge_strict": judge_strict,
        "gap": judge_strict - human_strict,
        "human_wilson": (low, high),
        "met": human_strict >= S3_MIN_HUMAN and judge_strict - human_strict <= S3_MAX_GAP,
    }


def judge(
    runs: Sequence[Sequence[Item]], human: Mapping[tuple[int, str], str] | None
) -> dict[str, Any]:
    """사전 등록 규칙 S1·S2·G1~G3·S3와 판정 문장을 계산한다(`human`이 없으면 S3 미정)."""
    per_run = [run_stats(items) for items in runs]
    s1_runs = sum(1 for s in per_run if s["strict_b"] is not None and s["strict_b"] >= TARGET)
    pc = paired_counts(runs)
    p = sign_test_one_sided(pc["improved"], pc["worsened"])
    total = sum(s["items"] for s in per_run)
    dropped = sum(s["dropped"] for s in per_run)
    reductions = reduction_rates(runs)
    checks: dict[str, Any] = {
        "S1": {"runs_at_target": s1_runs, "met": s1_runs >= S1_MIN_RUNS},
        "S2": {**pc, "p": p, "met": pc["improved"] > pc["worsened"] and p < S2_ALPHA},
        "G1": {
            "dropped": dropped,
            "total": total,
            "pooled": dropped / total if total else None,
            "met": bool(total)
            and dropped / total <= G1_POOLED
            and all(s["dropped"] / s["items"] <= G1_PER_RUN for s in per_run if s["items"]),
        },
        "G2": {
            "changed": len(reductions),
            "median_reduction": median(reductions) if reductions else None,
            "met": not reductions or median(reductions) <= G2_MEDIAN_REDUCTION,
        },
        "G3": {"worsened": pc["worsened"], "met": pc["worsened"] <= G3_MAX_WORSENED},
    }
    checks["S3"] = s3(runs, human) if human else {"n": 0, "met": None}
    rest = [checks[k]["met"] for k in ("S2", "G1", "G2", "G3", "S3")]
    if not checks["S1"]["met"]:
        label = "목표 미달"
    elif all(rest):
        label = "달성"
    elif any(m is None for m in rest) and all(m is not False for m in rest):
        label = "미정(사람 판정 전)"
    else:
        label = "개선 인정 안 함(검증 불충분)"
    return {"per_run": per_run, "checks": checks, "label": label}
