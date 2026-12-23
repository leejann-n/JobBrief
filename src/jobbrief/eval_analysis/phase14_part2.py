"""Phase 14 2부(사전 등록 R1~R7, D, E2 확장 T1~T6) 판정에 쓰는 계산.

커밋된 변환본(`data/eval/results/phase14/`)과 기존 결과 파일만 읽는다(LLM·네트워크 호출 없음).
규칙은 `docs/EVALUATION.md` "Phase 14 사전 등록"의 문장 그대로 옮긴 것이고, 사전 등록에
정의가 없어 분석 때 정한 부분(주장 단위 비교 방식 등)은 함수 설명에 "분석 때 정함"이라 적는다.
"""

from __future__ import annotations

import csv
import json
import math
import statistics
from collections import Counter
from itertools import combinations
from pathlib import Path
from typing import Any

from jobbrief.eval_analysis import analyses as an
from jobbrief.eval_analysis import stats

PHASE14 = an.RESULTS / "phase14"
DAY = "2026-12-22"
PARTIAL_RATE_ALLOWED = 0.07  # E4 strict 목표선 0.93의 반대편(부분 지지 허용 비율)
VERDICTS = ("supported", "partially_supported", "unsupported")
GAP_AXES = an.GAP_AXES


def _read(name: str, root: Path = PHASE14) -> Any:
    return json.loads((root / f"{name}.json").read_text(encoding="utf-8"))


# --- B. E4 새 high 4회 -----------------------------------------------------------------------


def e4_new_runs(root: Path = PHASE14) -> list[dict[str, Any]]:
    """새 4회 각각의 항목 수·판정 개수·허용 개수·회사별 분포·비용·실행 커밋."""
    out = []
    for i in range(1, 5):
        res, items = _read(f"{DAY}_e4_new{i}_result", root), _read(f"{DAY}_e4_new{i}_items", root)
        m, cfg = res["metrics"], res["config"]
        judged = [it for it in items if it["verdict"] is not None]
        n = len(judged)
        counts = Counter(it["verdict"] for it in judged)
        per: dict[str, list[int]] = {}
        for it in judged:
            slot = per.setdefault(it["corp_name"], [0, 0])
            slot[1] += 1
            slot[0] += it["verdict"] == "partially_supported"
        out.append(
            {
                "run": i,
                "n": n,
                "supported": counts["supported"],
                "partial": counts["partially_supported"],
                "unsupported": counts["unsupported"],
                "judge_errors": len(items) - n,
                "allowed": math.floor(PARTIAL_RATE_ALLOWED * n),
                "strict": counts["supported"] / n,
                "lenient": (counts["supported"] + counts["partially_supported"]) / n,
                "strict_passed": bool(m["strict_passed"]),
                "claims": int(m["claims_judged"]),
                "cost": float(cfg["cost_usd"]),
                "commit": cfg["run_context"]["git"]["commit"],
                "dirty": cfg["run_context"]["git"]["dirty"],
                "per_company": {c: (v[0], v[1]) for c, v in per.items()},
            }
        )
    return out


def summarize_runs(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """실행별 strict 비율·부분 지지 개수의 평균·표준편차·범위와 4회 풀링 구간."""
    strict = [r["strict"] for r in runs]
    partial = [r["partial"] for r in runs]
    pooled_n = sum(r["n"] for r in runs)
    pooled_partial = sum(r["partial"] for r in runs)
    pooled_supported = sum(r["supported"] for r in runs)
    return {
        "strict_mean": stats.mean(strict),
        "strict_sd": stats.sample_sd(strict),
        "strict_range": (min(strict), max(strict)),
        "partial_mean": stats.mean(partial),
        "partial_sd": stats.sample_sd(partial),
        "partial_range": (min(partial), max(partial)),
        "pooled_n": pooled_n,
        "pooled_partial": pooled_partial,
        "pooled_supported": pooled_supported,
        "pooled_unsupported": sum(r["unsupported"] for r in runs),
        "pooled_partial_ci": stats.wilson_interval(pooled_partial, pooled_n),
        "pooled_strict_ci": stats.wilson_interval(pooled_supported, pooled_n),
    }


def r1_verdict(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """R1: 실행별 부분 지지 개수가 허용 개수 이하인 횟수 k와 해석(k=0·4 안정, 1~3 판정 불가)."""
    passed = [r["partial"] <= r["allowed"] for r in runs]
    k = sum(passed)
    stable = k in (0, len(runs))
    return {
        "k": k,
        "of": len(runs),
        "passed_by_run": passed,
        "stable": stable,
        "direction": "통과" if k == len(runs) else ("미달" if k == 0 else "혼재"),
        "consistent_with_strict_flag": all(
            p == r["strict_passed"] for p, r in zip(passed, runs, strict=True)
        ),
    }


def r2_verdict(runs: list[dict[str, Any]], medium: tuple[int, int]) -> dict[str, Any]:
    """R2: medium 부분 지지 비율이 새 4회 최대 비율보다 크고 Fisher 단측 p<0.05인지."""
    k, n = medium
    pooled_k = sum(r["partial"] for r in runs)
    pooled_n = sum(r["n"] for r in runs)
    max_run = max(r["partial"] / r["n"] for r in runs)
    p = stats.fisher_exact(k, n - k, pooled_k, pooled_n - pooled_k, "greater")
    above_max = k / n > max_run
    return {
        "medium": (k, n),
        "medium_rate": k / n,
        "max_new_rate": max_run,
        "pooled": (pooled_k, pooled_n),
        "above_max": above_max,
        "p_one_sided": p,
        "effect": above_max and p < 0.05,
    }


def r3_verdict(runs: list[dict[str, Any]], bd: tuple[int, int]) -> dict[str, Any]:
    """R3: b·d 계열 풀링 부분 지지(k/n)를 새 4회 풀링과 Fisher 양측으로 비교."""
    k, n = bd
    pooled_k = sum(r["partial"] for r in runs)
    pooled_n = sum(r["n"] for r in runs)
    p = stats.fisher_exact(k, n - k, pooled_k, pooled_n - pooled_k, "two-sided")
    return {
        "bd": (k, n),
        "bd_rate": k / n,
        "pooled": (pooled_k, pooled_n),
        "pooled_rate": pooled_k / pooled_n,
        "p_two_sided": p,
        "effect": p < 0.05,
        "bd_ci": stats.wilson_interval(k, n),
        "pooled_ci": stats.wilson_interval(pooled_k, pooled_n),
    }


def prompt_series_pooled(root: Path = an.RESULTS) -> tuple[int, int, list[tuple[str, int, int]]]:
    """b·d 계열(b, b+d, v6) 세 실행의 부분 지지 합과 항목 합, 실행별 값."""
    parts = []
    for label in ("b 출력 축소 (12-16)", "b+d (12-16)", "v6 (12-16)"):
        m = an.read(an.E4_FILES[label], root)["metrics"]
        parts.append((label, int(m["items_partially_supported"]), int(m["items_judged"])))
    return sum(p[1] for p in parts), sum(p[2] for p in parts), parts


def medium_partial(root: Path = an.RESULTS) -> tuple[int, int]:
    """effort medium 실행(12-21)의 부분 지지·항목 수."""
    m = an.read(an.E4_FILES["effort medium (12-21)"], root)["metrics"]
    return int(m["items_partially_supported"]), int(m["items_judged"])


# --- C. E4 judge만 2회 -----------------------------------------------------------------------


def judge_passes(root: Path = PHASE14) -> list[list[dict[str, Any]]]:
    """같은 생성 결과(새 1회차)의 judge 3 pass 항목 기록(pass1은 원래 실행의 판정)."""
    names = [f"{DAY}_e4_new1_items", f"{DAY}_e4_rejudge2_items", f"{DAY}_e4_rejudge3_items"]
    return [_read(n, root) for n in names]


def _aligned(passes: list[list[dict[str, Any]]]) -> list[list[dict[str, Any]]]:
    ids = [[it["item_id"] for it in p] for p in passes]
    if any(i != ids[0] for i in ids):
        raise ValueError("pass마다 항목 ID·순서가 다릅니다")
    return passes


def strict_label(item: dict[str, Any]) -> str:
    """항목 단위 strict 라벨: supported 대 그 외."""
    return "supported" if item["verdict"] == "supported" else "other"


def claim_agreement(passes: list[list[dict[str, Any]]]) -> dict[str, Any]:
    """주장 단위 일치(분석 때 정함: 주장 분해는 pass마다 달라 문장으로 짝지을 수 없다).

    ① 같은 항목에서 세 pass의 주장 개수가 같은 항목 비율, ② 그런 항목에서 위치별 판정의 쌍별
    일치율, ③ 첫 주장(항목 제목이 말하는 핵심 주장)의 판정 쌍별 일치율(첫 주장은 프롬프트가
    정한 위치라 pass 간 대응이 가장 분명하다), ④ pass별 주장 판정 분포.
    """
    items = list(zip(*_aligned(passes), strict=True))
    same = [grp for grp in items if len({len(g["claims"]) for g in grp}) == 1 and grp[0]["claims"]]
    pos_pairs = pos_agree = 0
    for grp in same:
        for pos in range(len(grp[0]["claims"])):
            labels = [g["claims"][pos]["verdict"] for g in grp]
            for a, b in combinations(labels, 2):
                pos_pairs += 1
                pos_agree += a == b
    first = [
        [g["claims"][0]["verdict"] for g in grp] for grp in items if all(g["claims"] for g in grp)
    ]
    first_pairs = [(a, b) for lab in first for a, b in combinations(lab, 2)]
    dist = [Counter(c["verdict"] for it in p for c in it["claims"]) for p in passes]
    return {
        "items": len(items),
        "same_claim_count_items": len(same),
        "position_pairs": pos_pairs,
        "position_agreement": pos_agree / pos_pairs if pos_pairs else None,
        "first_claim_agreement": (
            sum(a == b for a, b in first_pairs) / len(first_pairs) if first_pairs else None
        ),
        "claims_per_pass": [sum(d.values()) for d in dist],
        "supported_claims_per_pass": [d["supported"] for d in dist],
    }


def judge_reproducibility(passes: list[list[dict[str, Any]]]) -> dict[str, Any]:
    """C 지표: strict 라벨 쌍별 일치율·κ, 뒤집힌 항목, pass별 부분 지지 개수, 주장 단위 일치."""
    passes = _aligned(passes)
    strict = [[strict_label(it) for it in p] for p in passes]
    verdict = [[it["verdict"] for it in p] for p in passes]
    pair_rows = []
    for (i, a), (j, b) in combinations(enumerate(strict, 1), 2):
        pair_rows.append(
            {
                "pair": f"pass{i}-pass{j}",
                "agreement": sum(x == y for x, y in zip(a, b, strict=True)) / len(a),
                "kappa": stats.cohens_kappa(a, b),
            }
        )
    partial = [sum(it["verdict"] == "partially_supported" for it in p) for p in passes]
    supported = [sum(it["verdict"] == "supported" for it in p) for p in passes]
    return {
        "n": len(passes[0]),
        "pairs": pair_rows,
        "agreement_mean": stats.pairwise_agreement(strict),
        "kappa_mean": stats.mean_pairwise_kappa(strict),
        "verdict3_agreement_mean": stats.pairwise_agreement(verdict),
        "verdict3_kappa_mean": stats.mean_pairwise_kappa(verdict),
        "flipped_strict": len(stats.flipped_indices(strict)),
        "flipped_verdict3": len(stats.flipped_indices(verdict)),
        "partial_per_pass": partial,
        "supported_per_pass": supported,
        "partial_range": max(partial) - min(partial),
        "claims": claim_agreement(passes),
    }


def r5_verdict(rep: dict[str, Any]) -> str:
    """R5: κ ≥ 0.6이면 보통 이상, 미만이면 judge 반복 필요, κ가 없으면 n/a."""
    k = rep["kappa_mean"]
    if k is None:
        return "n/a"
    return "보통 이상" if k >= 0.6 else "judge 노이즈가 strict 변동의 큰 몫"


def r6_verdict(rep: dict[str, Any]) -> bool:
    """R6: pass 간 부분 지지 개수 범위가 2 이상인지."""
    return rep["partial_range"] >= 2


# --- D. 뒤집힌 항목의 사람 판정 --------------------------------------------------------------


def read_human_sheet(path: Path) -> list[dict[str, str]]:
    """사람 판정이 적힌 ID 시트(CSV)."""
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def human_vs_judge(
    sheet: list[dict[str, str]], passes: list[list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    """사람 판정과 judge 3 pass 다수결(3분류)·strict 다수결을 항목별로 맞춰 본다."""
    by_id = [{it["item_id"]: it for it in p} for p in passes]
    rows = []
    for r in sheet:
        votes = [m[r["item_id"]]["verdict"] for m in by_id]
        top, cnt = Counter(votes).most_common(1)[0]
        human = r["human_verdict"].strip()
        strict_votes = ["supported" if v == "supported" else "other" for v in votes]
        s_top, s_cnt = Counter(strict_votes).most_common(1)[0]
        rows.append(
            {
                "sheet_id": r["sheet_id"],
                "item_id": r["item_id"],
                "corp": r["corp_name"],
                "judge_votes": votes,
                "majority": top if cnt >= 2 else None,
                "human": human,
                "match": (human == top) if cnt >= 2 else None,
                "strict_majority": s_top,
                "human_strict": "supported" if human == "supported" else "other",
                "strict_match": ("supported" if human == "supported" else "other") == s_top,
            }
        )
    return rows


# --- E. E6 judge만 3회 -----------------------------------------------------------------------


def e6_passes(root: Path = an.RESULTS) -> list[dict[str, Any]]:
    """원판정(12-16 e) + 새 3회, 총 4 pass의 결과(지표·항목)."""
    names = ["2026-12-16_gap_judge_e"] + [f"phase14/{DAY}_e6_judge{i}_result" for i in (2, 3, 4)]
    return [json.loads((root / f"{n}.json").read_text(encoding="utf-8")) for n in names]


def _score(item: dict[str, Any], axis: str) -> int | None:
    s = item["scores"][axis]["score"]
    return None if s is None else int(s)


def e6_noise(passes: list[dict[str, Any]]) -> dict[str, Any]:
    """E 지표: pass별 mean_overall과 범위, 항목·축별 pass 간 SD, 축별 quadratic-weighted κ."""
    items = [{i["item_id"]: i for i in p["config"]["items"] if not i.get("error")} for p in passes]
    ids = sorted(set.intersection(*(set(m) for m in items)))
    overall = [float(p["metrics"]["mean_overall"]) for p in passes]
    axis_means = {ax: [float(p["metrics"][f"mean_{ax}"]) for p in passes] for ax in GAP_AXES}
    item_sd = []
    for iid in ids:
        per_pass = []
        for m in items:
            vals = [_score(m[iid], ax) for ax in GAP_AXES]
            vals = [v for v in vals if v is not None]
            per_pass.append(statistics.fmean(vals))
        sd = stats.sample_sd(per_pass)
        item_sd.append(sd if sd is not None else 0.0)
    axis_sd: dict[str, float] = {}
    axis_kappa: dict[str, float | None] = {}
    for ax in GAP_AXES:
        sds, ks = [], []
        for iid in ids:
            vals = [_score(m[iid], ax) for m in items]
            if all(v is not None for v in vals):
                sds.append(stats.sample_sd([float(v) for v in vals]) or 0.0)  # type: ignore[arg-type]
        axis_sd[ax] = statistics.fmean(sds) if sds else float("nan")
        for a, b in combinations(range(len(passes)), 2):
            pairs = [(_score(items[a][i], ax), _score(items[b][i], ax)) for i in ids]
            pairs = [(x, y) for x, y in pairs if x is not None and y is not None]
            k = stats.weighted_kappa([x for x, _ in pairs], [y for _, y in pairs], [1, 2, 3, 4, 5])
            if k is not None:
                ks.append(k)
        axis_kappa[ax] = statistics.fmean(ks) if ks else None
    return {
        "n_items": len(ids),
        "overall": overall,
        "range": max(overall) - min(overall),
        "axis_means": axis_means,
        "item_sd_mean": statistics.fmean(item_sd),
        "item_sd_max": max(item_sd),
        "axis_sd": axis_sd,
        "axis_kappa": axis_kappa,
        "costs": [p["config"].get("cost_usd") for p in passes],
    }


# --- F. E2 확장(T1~T6) ----------------------------------------------------------------------

FINANCIAL_CORPS = {"KB금융지주", "신한지주", "삼성생명"}


def _corp_names(obj: Any) -> set[str]:
    """정답 정의(중첩 포함) 안의 모든 `corp` 값. 비율 질문은 num·den 안에 회사가 있다."""
    if isinstance(obj, dict):
        found = {obj["corp"]} if isinstance(obj.get("corp"), str) else set()
        for value in obj.values():
            found |= _corp_names(value)
        return found
    if isinstance(obj, list):
        return set().union(*(_corp_names(v) for v in obj)) if obj else set()
    return set()


def e2_ext(
    root: Path = an.RESULTS, questions: Path = Path("data/eval/finance_qa_ext.jsonl")
) -> dict:
    """사전 등록 F-1의 T1~T6 값과 유형별·업종별·반복 일치."""
    res = an.read("2026-12-22_finance_qa_ext_medium", root)
    runs = an.read("2026-12-22_finance_qa_ext_medium_outputs", root)
    m = res["metrics"]
    corps: dict[str, set[str]] = {}
    for line in questions.read_text(encoding="utf-8").splitlines():
        q = json.loads(line)
        corps[q["id"]] = _corp_names(q["expect"])
    first = runs[0]
    by_type: dict[str, list[bool]] = {}
    by_sector: dict[str, list[bool]] = {"금융업": [], "비금융": [], "회사 없음": []}
    for q in first:
        by_type.setdefault(q["type"], []).append(bool(q["correct"]))
        cs = corps[q["id"]]
        key = "회사 없음" if not cs else ("금융업" if cs & FINANCIAL_CORPS else "비금융")
        by_sector[key].append(bool(q["correct"]))
    same = sum(len({r[i]["correct"] for r in runs}) == 1 for i in range(len(first)))
    return {
        "metrics": m,
        "run_correct": [sum(q["correct"] for q in r) for r in runs],
        "by_type": {t: (sum(v), len(v)) for t, v in sorted(by_type.items())},
        "by_sector": {t: (sum(v), len(v)) for t, v in by_sector.items()},
        "repeat_agreement": same / len(first),
        "all": rate_pair(sum(q["correct"] for q in first), len(first)),
        "cost": float(m["cost_usd"]),
        "seconds_mean": float(m["seconds_mean"]),
    }


def rate_pair(k: int, n: int) -> an.Rate:
    """k/n과 Wilson 구간."""
    return an.rate("전체", k, n)
