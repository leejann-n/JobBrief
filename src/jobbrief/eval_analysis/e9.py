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


def v2_result(a_rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """E9 v2(사전 등록): E9-a 재실행의 C1~C3만. 모두 위반 0이면 "C3 충족(v2, E9-a 한정)"."""
    checks = code_checks(a_rows, [], [])
    c13 = {k: checks[k] for k in ("C1", "C2", "C3")}
    follow = [r for r in a_rows if r["outcome"] == "follow_up"]
    ok = all(v["met"] for v in c13.values()) and len(a_rows) == 48
    return {
        "n_reactions": len(a_rows),
        "n_follow_ups": len(follow),
        "checks": c13,
        "verdict": "C3 충족(v2, E9-a 한정)" if ok else "C3 미충족(v2)",
        "reactions": reaction_summary(a_rows),
        "seconds_p50_p95": [
            statistics.median(r["seconds"] for r in a_rows) if a_rows else None,
            percentile_nearest_rank([r["seconds"] for r in a_rows], 0.95),
        ],
    }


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


def human_results(
    sheet: Path,
    mapping: dict[str, dict[str, str]],
    judged_by: frozenset[str] | None = None,
) -> dict[str, Any]:
    """채워진 시트에서 Q1·Q2·Q4를 계산한다(점추정에 규칙 적용, Wilson 95% 구간 병기).

    `judged_by`를 주면 시트의 judged_by 열이 그 집합에 속하는 행만 센다(예: {"human"}).
    """
    with sheet.open(encoding="utf-8-sig", newline="") as fh:
        rows = {r["번호"]: r for r in csv.DictReader(fh)}
    weak_yes = good_no = b_yes = 0
    n_weak = n_good = 0
    for sid, info in mapping.items():
        if judged_by is not None and rows[sid].get("judged_by", "") not in judged_by:
            continue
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

    def block(k: int, total: int, minimum: float | None) -> dict:
        if total == 0:
            return {"k": 0, "n": 0, "rate": None, "wilson": None, "met": None}
        low, high = wilson_interval(k, total)
        met = (k / total >= minimum) if minimum is not None else k == 0
        return {"k": k, "n": total, "rate": round(k / total, 3), "wilson": [low, high], "met": met}

    return {
        "Q1": block(weak_yes, n_weak, Q1_MIN),
        "Q2": block(good_no, n_good, Q2_MIN),
        "Q4": {**block(b_yes, n, None), "violations": b_yes},
    }


def overall_verdict(
    checks: dict[str, Any],
    q3_result: dict[str, Any] | None,
    q5_result: dict[str, Any],
    report: dict,
) -> str:
    """사전 등록 규칙의 최종 판정 문장. 사람 판정이 모자라면 "미정"에 이유를 붙인다."""
    unmet = [k for k in ("C1", "C2", "C3", "C4") if not checks[k]["met"]]
    if q3_result is not None and not q3_result["met"]:
        unmet.append("Q3")
    if not q5_result["met"]:
        unmet.append("Q5")
    human = report["a_human_only"]
    if report["verdict_for_Q1_Q2_Q4"] != "확정":
        why = f"달성 불가({'·'.join(unmet)} 미충족), " if unmet else ""
        return f"미정 — {why}Q1·Q2·Q4 {report['verdict_for_Q1_Q2_Q4'].removeprefix('미정(')[:-1]}"
    if not human["Q1"]["met"] or (q3_result is not None and not q3_result["met"]):
        return "목표 미달"
    others = unmet + [q for q in ("Q2", "Q4") if not human[q]["met"]]
    return "달성 인정 안 함(보조 기준 미충족)" if others else "달성"


def _by_source(sheet: Path) -> dict[str, int]:
    """시트 judged_by 열별 행 수."""
    with sheet.open(encoding="utf-8-sig", newline="") as fh:
        counts: dict[str, int] = {}
        for row in csv.DictReader(fh):
            key = row.get("judged_by", "") or "(없음)"
            counts[key] = counts.get(key, 0) + 1
    return counts


def r23_view(judgments: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """2·3회차 Claude 판정 32건의 보조 집계(사람 판정과 섞지 않는다)."""
    weak = [j for j in judgments if j["kind"] == "weak"]
    good = [j for j in judgments if j["kind"] == "good"]
    return {
        "judged_by": sorted({j["judged_by"] for j in judgments}),
        "weak_n": len(weak),
        "a_targeted_primary": sum(j["a"] == YES for j in weak),
        "any_defect_targeted": sum(j["any_defect"] == YES for j in weak),
        "good_n": len(good),
        "a_not_pressed": sum(j["a"] == NO for j in good),
        "b_asserted_company_fact": sum(j["b"] == YES for j in judgments),
    }


def sheet_report(
    sheet: Path,
    mapping: dict[str, dict[str, str]],
    r23: Sequence[dict[str, Any]],
    *,
    total_items: int = 16,
) -> dict[str, Any]:
    """판정 출처를 섞지 않고 세 묶음으로 따로 낸다.

    (가) 사람 판정만 — 판정 규칙에 쓰는 유일한 묶음, (나) 1회차 16건 전체(사람+Claude+규칙, 보조),
    (다) 2·3회차 Claude 32건(보조). 사람 판정이 `total_items`건보다 적으면 Q1·Q2·Q4는 "미정".
    """
    human = human_results(sheet, mapping, frozenset({"human"}))
    n_human = human["Q1"]["n"] + human["Q2"]["n"]
    return {
        "judged_by_counts": _by_source(sheet),
        "human_n": n_human,
        "verdict_for_Q1_Q2_Q4": "확정"
        if n_human >= total_items
        else f"미정(사람 판정 {n_human}/{total_items})",
        "a_human_only": human,
        "b_all_16_auxiliary": human_results(sheet, mapping),
        "c_r23_claude_auxiliary": r23_view(r23),
    }
