"""E7 사후 오탐 분석 집계(LLM 없음): 라벨 집계, 우선순위, 규칙 적용 정정."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from jobbrief.config import get_settings
from jobbrief.eval.review_fp import RULE_FIXES, analyze, pair_label, read_cases

EVAL = get_settings().data_dir / "eval"
CSV_PATH = EVAL / "review_pilot" / "fp_cases_2026-12-16.csv"
JUDGE_PATH = EVAL / "results" / "2026-12-15_review_judge.json"
JUDGE_METRICS = {"false_alarm_pairs": 3, "clean_pairs": 10, "false_alarm_rate": 0.3}


def _row(case: str, draft: str, flaw: str, label: str) -> dict[str, str]:
    return {
        "case_id": case,
        "draft_id": draft,
        "flaw_type": flaw,
        "human_label": label,
        "human_note": "",
    }


def test_pair_label_priority() -> None:
    assert pair_label({"weak", "misclass", "absent"}) == "absent"
    assert pair_label({"weak", "misclass"}) == "misclass"
    assert pair_label({"weak", "other"}) == "weak"
    assert pair_label({"other"}) == "other"


def test_analyze_counts_rows_pairs_and_rule_fix() -> None:
    rows = [
        _row("fp-01", "g1", "no_numbers", "weak"),
        _row("fp-02", "g1", "no_numbers", "misclass"),  # 같은 쌍 → misclass가 우선
        _row("fp-33", "f4", "not_front_loaded", "other"),  # 정정 대상(쌍 전체가 fp-33)
        _row("fp-34", "g2", "off_intent", "weak"),
    ]
    metrics = {"false_alarm_pairs": 3, "clean_pairs": 10, "false_alarm_rate": 0.3}
    result = analyze(rows, metrics, "x.csv")
    m = result.metrics
    assert (m["rows_weak"], m["rows_misclass"], m["rows_other"], m["rows_absent"]) == (2, 1, 1, 0)
    assert (m["pairs_weak"], m["pairs_misclass"], m["pairs_other"]) == (1, 1, 1)
    assert m["rule_fix_pairs_removed"] == 1 and m["false_alarm_pairs_corrected"] == 2
    assert m["false_alarm_rate_corrected"] == 0.2  # 분모 10 유지
    assert m["false_alarm_rate_corrected_denominator_excluded"] == round(2 / 9, 4)
    assert m["passed_corrected"] is True and m["matches_user_reported"] is False


def test_rule_fix_keeps_pair_when_it_has_other_findings() -> None:
    rows = [
        _row("fp-33", "f4", "not_front_loaded", "other"),
        _row("fp-50", "f4", "not_front_loaded", "weak"),
    ]
    result = analyze(rows, {"false_alarm_pairs": 1, "clean_pairs": 5, "false_alarm_rate": 0.2}, "x")
    assert result.metrics["rule_fix_pairs_removed"] == 0
    assert result.metrics["false_alarm_pairs_corrected"] == 1


def test_analyze_rejects_mismatched_fix_and_pair_count() -> None:
    with pytest.raises(ValueError, match="정정 대상"):
        analyze([_row("fp-33", "g1", "no_numbers", "weak")], JUDGE_METRICS, "x")
    with pytest.raises(ValueError, match="오탐 쌍 수"):
        analyze([_row("fp-33", "f4", "not_front_loaded", "other")], JUDGE_METRICS, "x")


def test_read_cases_rejects_blank_or_unknown_label(tmp_path: Path) -> None:
    path = tmp_path / "c.csv"
    for bad in ("", "strong"):
        path.write_text(f"case_id,human_label\nfp-01,{bad}\n", encoding="utf-8")
        with pytest.raises(ValueError):
            read_cases(path)


def test_saved_labeled_csv_matches_judge_result_and_reported_counts() -> None:
    """저장된 라벨 CSV: 라벨 외 열이 judge 결과와 일치하고, 집계가 사용자가 센 값과 같다."""
    judge = json.loads(JUDGE_PATH.read_text("utf-8"))
    rows = read_cases(CSV_PATH)
    assert len(rows) == 48 and {r["case_id"] for r in rows} == {f"fp-{i:02d}" for i in range(1, 49)}
    items = {i["draft_id"]: i for i in judge["config"]["items"]}
    for r in rows:
        item = items[r["draft_id"]]
        assert r["flaw_type"] in item["detection"]["false_alarms"]
        assert r["flaw_type"] in item["tags"][r["finding_id"]]
        assert r["judge_reason"] == item["tag_notes"][r["finding_id"]]
    assert set(RULE_FIXES) <= {r["case_id"] for r in rows}
    result = analyze(rows, judge["metrics"], CSV_PATH.name)
    m = result.metrics
    assert m["matches_user_reported"] is True and m["absent_claims"] == 0
    assert (m["false_alarm_pairs_original"], m["false_alarm_pairs_corrected"]) == (18, 17)
    assert m["false_alarm_rate_corrected"] == round(17 / 33, 4)
    assert m["passed_corrected"] is False


def test_labeled_csv_has_expected_header() -> None:
    with CSV_PATH.open(newline="", encoding="utf-8-sig") as fh:
        header = next(csv.reader(fh))
    assert header == [
        "case_id", "draft_id", "flaw_type", "finding_id", "finding_text",
        "judge_reason", "human_label", "human_note",
    ]  # fmt: skip
