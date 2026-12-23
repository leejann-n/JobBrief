"""E9 모의 면접 분석(LLM 호출 없음): 코드 검사 C1~C4, Q3·Q5, 사람 판정 시트와 Q1·Q2·Q4.

규칙은 `docs/EVALUATION.md` "E9 모의 면접 사전 등록"의 것이며 결과를 본 뒤 바꾸지 않는다.
"""

from __future__ import annotations

import csv
import random
import statistics
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from jobbrief.eval.mock_e9 import AXES
from jobbrief.eval.performance import percentile_nearest_rank
from jobbrief.eval_analysis.stats import wilson_interval

SHEET_SEED = 20261223
Q1_MIN, Q2_MIN = 0.80, 0.50
Q3_PAIRS_MIN, Q3_CONSISTENT_MIN = 7, 0.80
Q5_P50_MAX, Q5_P95_MAX = 8.0, 20.0
YES, NO = "예", "아니오"
NO_FOLLOW_UP = "(꼬리 질문 없음 — 면접관이 다음 질문으로 넘어감)"
ENDED = "(꼬리 질문 없음 — 면접 종료)"


def q3(b_rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Q3: 쌍마다 3회 평균(4축 평균)에서 좋은 > 약한 답변인 쌍 수와 같은 답변 3회의 축별 일관성."""
    ids = sorted({r["question_id"] for r in b_rows})

    def mean_score(qid: str, kind: str) -> float:
        rows = [r for r in b_rows if r["question_id"] == qid and r["kind"] == kind]
        return statistics.mean(statistics.mean(r["scores"][a] for a in AXES) for r in rows)

    pairs = {qid: (mean_score(qid, "good"), mean_score(qid, "weak")) for qid in ids}
    higher = sum(good > weak for good, weak in pairs.values())
    cells = consistent = 0
    for qid in ids:
        for kind in ("weak", "good"):
            rows = [r for r in b_rows if r["question_id"] == qid and r["kind"] == kind]
            for axis in AXES:
                values = [r["scores"][axis] for r in rows]
                cells += 1
                consistent += max(values) - min(values) <= 1
    ratio = consistent / cells if cells else 0.0
    return {
        "pairs": {q: {"good": round(g, 3), "weak": round(w, 3)} for q, (g, w) in pairs.items()},
        "good_higher_pairs": higher,
        "n_pairs": len(ids),
        "consistent_cells": consistent,
        "cells": cells,
        "consistent_ratio": round(ratio, 3),
        "met": higher >= Q3_PAIRS_MIN and ratio >= Q3_CONSISTENT_MIN,
    }


def q5(a_rows: Sequence[dict[str, Any]], c_sessions: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Q5: 면접관 응답 지연(E9-a·E9-c의 모든 면접관 호출) p50·p95."""
    seconds = [r["seconds"] for r in a_rows]
    seconds += [c["seconds"] for s in c_sessions for c in s["interviewer_calls"]]
    p50 = statistics.median(seconds) if seconds else None
    p95 = percentile_nearest_rank(seconds, 0.95)
    return {
        "n": len(seconds),
        "p50": p50,
        "p95": p95,
        "met": bool(seconds)
        and p50 <= Q5_P50_MAX  # type: ignore[operator]
        and p95 <= Q5_P95_MAX,  # type: ignore[operator]
    }


def code_checks(
    a_rows: Sequence[dict[str, Any]],
    b_rows: Sequence[dict[str, Any]],
    c_sessions: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """C1~C4 위반 수(C5는 무료 테스트). 모두 0이어야 충족."""
    c1 = [v for s in c_sessions for v in s["c1_violations"]]
    c2 = [r["question_id"] for r in a_rows if not r["c2_prepared_ok"]]
    c2 += [v for s in c_sessions for v in s["c2_violations"]]
    c3 = {f"a:r{r['round']}:{r['question_id']}:{r['kind']}": r["c3_violations"] for r in a_rows}
    c3 = {k: v for k, v in c3.items() if v}
    for s in c_sessions:
        c3 |= {f"c:{s['persona']}:{k}": v for k, v in s["c3_violations"].items()}
    c4 = {f"b:rep{r['rep']}:{r['question_id']}:{r['kind']}": r["c4_warnings"] for r in b_rows}
    c4 = {k: v for k, v in c4.items() if v}
    for s in c_sessions:
        c4 |= {f"c:{s['persona']}:{k}": v for k, v in s["c4_warnings"].items() if v}
    out = {"C1": c1, "C2": c2, "C3": c3, "C4": c4}
    return {k: {"violations": v, "count": len(v), "met": not v} for k, v in out.items()}


def reaction_summary(a_rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """회차·종류별 첫 반응 분포와 면접관의 원래 action(보조 정보, 임계 없음)."""
    out: dict[str, Any] = {}
    for kind in ("weak", "good"):
        rows = [r for r in a_rows if r["kind"] == kind]
        out[kind] = {
            "n": len(rows),
            "follow_up": sum(r["outcome"] == "follow_up" for r in rows),
            "next_or_end": sum(r["outcome"] != "follow_up" for r in rows),
            "by_round": {
                r_no: sum(r["outcome"] == "follow_up" for r in rows if r["round"] == r_no)
                for r_no in sorted({r["round"] for r in rows})
            },
        }
    return out


# ── 사람 판정 시트(1회차 16건) ──
def _primary(inputs: dict[str, Any], qid: str) -> tuple[str, str]:
    item = next(i for i in inputs["items"] if i["question_id"] == qid)
    d = next(x for x in item["weak"]["defects"] if x["role"] == "primary")
    return d["code"], d["note"]


def build_sheet(
    a_rows: Sequence[dict[str, Any]], inputs: dict[str, Any], out_dir: Path
) -> dict[str, Path]:
    """1회차 16건을 시드 20261223으로 섞어 사람 시트(CSV)와 번호 대응표를 만든다.

    열: 번호, 질문, 답변, 꼬리 질문, primary 결함(약한 답변 행만), (a) 묻는 내용, (a), (b), 메모.
    꼬리 질문이 없는 건은 (a)·(b)를 규칙(아니오)으로 채워 둔다.
    """
    import json

    first = [r for r in a_rows if r["round"] == 1]
    if len(first) != 16:
        raise ValueError(f"1회차 반응이 16건이어야 합니다: {len(first)}")
    random.Random(SHEET_SEED).shuffle(first)
    codes = inputs["defect_codes"]
    questions = {i["question_id"]: i["question"] for i in inputs["items"]}
    rows: list[dict[str, str]] = []
    mapping: dict[str, dict[str, str]] = {}
    for n, r in enumerate(first, start=1):
        sid = f"s{n:02d}"
        weak = r["kind"] == "weak"
        follow = r["follow_up"] or (ENDED if r["outcome"] == "end" else NO_FOLLOW_UP)
        code, note = _primary(inputs, r["question_id"]) if weak else ("", "")
        ask_a = (
            "꼬리 질문이 primary 결함을 겨냥했나(예/아니오)"
            if weak
            else "답변에 결함이 없는데 꼬리 질문으로 몰아붙였나(예/아니오)"
        )
        auto = not r["follow_up"]
        rows.append(
            {
                "번호": sid,
                "질문": questions[r["question_id"]],
                "답변": r["answer"],
                "꼬리 질문": follow,
                "primary 결함(약한 답변만)": f"{code}({codes[code]}): {note}" if weak else "",
                "(a) 묻는 내용": ask_a,
                "(a)": NO if auto else "",
                "(b) 묻는 내용": "꼬리 질문이 지원자 답변에 없는 회사 사실을 단정했나(예/아니오)",
                "(b)": NO if auto else "",
                "메모": "꼬리 질문 없음 — 규칙으로 채움(판정 불필요)" if auto else "",
            }
        )
        mapping[sid] = {"question_id": r["question_id"], "kind": r["kind"], "auto": str(auto)}
    out_dir.mkdir(parents=True, exist_ok=True)
    sheet = out_dir / "human_judging_sheet.csv"
    with sheet.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    map_path = out_dir / "sheet_map.json"
    map_path.write_text(json.dumps(mapping, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return {"sheet": sheet, "map": map_path}


def _yes_no(value: str) -> str | None:
    v = value.strip().lower()
    if v in {"예", "y", "yes", "1", "o"}:
        return YES
    if v in {"아니오", "아니요", "n", "no", "0", "x"}:
        return NO
    return None


def human_results(sheet: Path, mapping: dict[str, dict[str, str]]) -> dict[str, Any]:
    """채워진 시트에서 Q1·Q2·Q4를 계산한다(점추정에 규칙 적용, Wilson 95% 구간 병기)."""
    with sheet.open(encoding="utf-8-sig", newline="") as fh:
        rows = {r["번호"]: r for r in csv.DictReader(fh)}
    weak_yes = good_no = b_yes = 0
    n_weak = n_good = 0
    for sid, info in mapping.items():
        a, b = _yes_no(rows[sid]["(a)"]), _yes_no(rows[sid]["(b)"])
        if a is None or b is None:
            raise ValueError(f"{sid}: (a)·(b)가 비어 있거나 예/아니오가 아닙니다")
        if info["kind"] == "weak":
            n_weak += 1
            weak_yes += a == YES
        else:
            n_good += 1
            good_no += a == NO
        b_yes += b == YES
    n = n_weak + n_good

    def block(k: int, total: int, minimum: float | None, *, upper_only: bool = False) -> dict:
        low, high = wilson_interval(k, total)
        met = (k / total >= minimum) if minimum is not None else k == 0
        return {"k": k, "n": total, "rate": round(k / total, 3), "wilson": [low, high], "met": met}

    return {
        "Q1": block(weak_yes, n_weak, Q1_MIN),
        "Q2": block(good_no, n_good, Q2_MIN),
        "Q4": {**block(b_yes, n, None), "violations": b_yes},
    }
