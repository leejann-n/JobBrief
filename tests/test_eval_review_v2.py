"""E7 v2 평가 집계·judge·비교(가짜 LLM만 사용, 외부 호출 없음)."""

from __future__ import annotations

import json
from pathlib import Path

from jobbrief.config import get_settings
from jobbrief.eval.review_compare import compare, v1_term_baseline
from jobbrief.eval.review_judge import load_rubric, tag_inputs
from jobbrief.eval.review_judge_v2 import run_review_judge_v2_suite
from jobbrief.eval.review_pilot import (
    ReviewOutcome,
    load_input,
    load_key,
    load_specs,
    read_draft,
    summarize,
)
from jobbrief.eval.review_rules import Violation
from jobbrief.eval.review_sheet import AXES
from jobbrief.eval.review_v2 import augment_run_result, judge_draft_v2, severity_map
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.documents import (
    CharCount,
    EssayReview,
    Improvement,
    RewriteExample,
    RubricScore,
    RubricScores,
)

EVAL = get_settings().data_dir / "eval"
PILOT = EVAL / "review_pilot"
HIGH = {"intent_fit": 5, "structure": 5, "specificity": 5, "company_fit": 5, "readability": 5}


def _review(
    severity: str | None = "weak",
    strengths: list[str] | None = None,
    examples: list[RewriteExample] | None = None,
) -> EssayReview:
    s = RubricScore(score=4, reason="근거")
    return EssayReview(
        question_id="q1",
        scores=RubricScores(intent_fit=s, structure=s, specificity=s, company_fit=s, readability=s),
        strengths=strengths if strengths is not None else ["첫 문장이 결론입니다"],
        improvements=[Improvement(problem="수치가 약함", how_to_fix="숫자", severity=severity)],
        rewrite_examples=examples or [],
        missing_info=["개선율이 있나요?"],
        char_count=CharCount(with_spaces=100, without_spaces=80, limit=700),
    )


# ── 판정(v2 정의 / v1 정의) ──
def test_only_missing_improvements_count_in_v2_definition() -> None:
    sev = {"I1": "missing", "I2": "weak"}
    tags = {"I1": ["no_numbers"], "I2": ["no_company_link"], "R3": ["no_company_link"]}
    d = judge_draft_v2("f2", ["no_numbers"], tags, sev, HIGH)
    assert d.v2.detected == ["no_numbers"] and d.v2.false_alarms == []
    assert d.v1def.false_alarms == ["no_company_link"]  # v1 정의로는 weak·점수 이유도 오탐
    assert d.weak_findings == {"no_company_link": ["I2"]}


def test_planted_flaw_marked_only_weak_is_listed_with_cause() -> None:
    tags = {"I1": ["no_numbers"], "E1": ["no_numbers"]}
    weak = judge_draft_v2("f2", ["no_numbers"], tags, {"I1": "weak"}, HIGH)
    assert weak.v2.detected == [] and weak.v1def.detected == ["no_numbers"]
    assert weak.missed == [
        {
            "draft": "f2",
            "flaw": "no_numbers",
            "cause": "weak_only",
            "weak_ids": ["I1"],
            "other_ids": ["E1"],
        }
    ]
    non_i = judge_draft_v2("f2", ["no_numbers"], {"R3": ["no_numbers"]}, {}, HIGH)
    assert non_i.missed[0]["cause"] == "non_I_only" and non_i.missed[0]["other_ids"] == ["R3"]
    none = judge_draft_v2("f2", ["no_numbers"], {"I1": ["other"]}, {"I1": "missing"}, HIGH)
    assert none.missed[0]["cause"] == "not_flagged"


def test_unrated_severity_is_not_counted_and_rules_apply_to_both_definitions() -> None:
    d = judge_draft_v2("g1", [], {"I1": ["no_numbers"]}, {"I1": None}, HIGH)
    assert d.v2.false_alarms == [] and d.weak_findings == {}
    # f4: 구조 지적(지원 동기가 앞에 없음)은 파생이라 두 정의 모두 오탐이 아니다
    f4 = judge_draft_v2("f4", ["off_intent"], {"I1": ["not_front_loaded"]}, {"I1": "missing"}, HIGH)
    assert f4.v2.false_alarms == [] and f4.v1def.false_alarms == []
    assert f4.v2.derived_findings == ["I1"]
    # f3·m2: 포부 막연함은 회사 연결 없음과 같은 흠
    f3 = judge_draft_v2(
        "f3", ["no_company_link"], {"I1": ["aspiration_vague"]}, {"I1": "weak"}, HIGH
    )
    assert f3.missed[0]["cause"] == "weak_only"
    f3_ok = judge_draft_v2(
        "f3", ["no_company_link"], {"I1": ["aspiration_vague"]}, {"I1": "missing"}, HIGH
    )
    assert f3_ok.v2.detected == ["no_company_link"]


def test_severity_map_numbers_improvements_like_finding_ids() -> None:
    review = _review("missing")
    assert severity_map(review) == {"I1": "missing"}


# ── 첨삭 실행 결과 보강 ──
def test_augment_run_result_separates_raw_and_final_quote_accuracy_and_term_loss() -> None:
    specs = {s.id: s for s in load_specs(load_key(PILOT))}
    inputs = {k: load_input(PILOT, k) for k in {s.posting for s in specs.values()}}
    drafts = {i: read_draft(PILOT, s) for i, s in specs.items()}
    lost = RewriteExample(
        original="삼성전자 반도체 공정 데이터 분석 직무에서도 로그를 정리했습니다.",
        suggestion="로그를 정리했습니다.",
        reason="이유",
    )
    raw = _review("missing", strengths=['"초안에 없는 문장을 요약해 인용합니다"'], examples=[lost])
    final = _review("missing", strengths=["초안에 없는 문장을 요약해 인용합니다"])  # 필터 후
    outcome = ReviewOutcome(
        draft_id="g1",
        review=final,
        raw_review=raw,
        raw_examples=[lost],
        final_violations=[],
        raw_violations=[Violation(kind="invented_number", field="x", detail="[99]")],
    )
    base = summarize([outcome], [specs["g1"]])
    result = augment_run_result(base, [outcome], specs, inputs, drafts)
    m = result.metrics
    assert result.suite == "review_run_v2"
    assert (m["quote_raw_misquoted"], m["quote_accuracy_raw"]) == (1, 0.0)
    assert m["quote_final_misquoted"] == 0 and m["quote_passed_raw"] is False
    assert (m["term_lost_examples_raw"], m["term_lost_examples_final"]) == (1, 0)
    assert (m["improvements_total"], m["improvements_missing"], m["improvements_weak"]) == (1, 1, 0)
    assert m["extra_violations_raw"] == 1 and m["preregistered_violations_raw"] == 0


# ── judge v2 ──
def _tag_json(ids: list[str], category: str) -> str:
    return json.dumps(
        {"findings": [{"id": i, "categories": [category], "note": ""} for i in ids]},
        ensure_ascii=False,
    )


def test_judge_v2_suite_runs_two_calls_per_draft_and_never_shows_severity_to_tagger() -> None:
    review = _review("weak")
    ids = [i for i, _ in tag_inputs(review)]
    scores = json.dumps({a: {"score": 5, "note": ""} for a in AXES})
    llm = FakeLLMClient([_tag_json(ids, "no_numbers"), scores])
    outputs = {"outcomes": [ReviewOutcome(draft_id="g1", review=review).model_dump()]}
    result = run_review_judge_v2_suite(llm, outputs, PILOT, load_rubric(EVAL / "rubrics.md"))
    m = result.metrics
    assert result.suite == "review_judge_v2" and len(llm.calls) == 2
    assert "severity" not in llm.calls[0][1] and "weak" not in llm.calls[0][1]
    assert m["false_alarm_pairs"] == 0 and m["v1def_false_alarm_pairs"] == 1  # g1에 수치 없음 지적
    assert m["improvements_weak"] == 1 and m["weak_findings_tagged_as_flaw_type"] == 1
    assert m["mean_overall"] == 5.0 and m["rubric_passed"] is True


def test_judge_v2_records_retry_reason_and_counts_all_calls_in_cost() -> None:
    review = _review("missing")
    ids = [i for i, _ in tag_inputs(review)]
    scores = json.dumps({a: {"score": 4, "note": ""} for a in AXES})
    llm = FakeLLMClient(["JSON이 아님", _tag_json(ids, "none"), scores])
    outputs = {"outcomes": [ReviewOutcome(draft_id="g1", review=review).model_dump()]}
    result = run_review_judge_v2_suite(llm, outputs, PILOT, load_rubric(EVAL / "rubrics.md"))
    item = result.config["items"][0]
    assert len(item["retry_events"]) == 1 and item["retry_events"][0]["response_chars"] == 8
    assert result.metrics["judge_retry_events"] == 1
    assert result.config["usage"]["all"]["calls"] == 3  # 실패한 첫 호출까지 센다
    assert any(f["kind"] == "judge_retry" and f["draft"] == "g1" for f in result.failures)


# ── 비교 ──
def test_v1_term_baseline_on_saved_v1_outputs_uses_full_phrases_only() -> None:
    outputs = json.loads((EVAL / "results/2026-12-15_review_run_outputs.json").read_text("utf-8"))
    assert v1_term_baseline(outputs, PILOT) == (5, 29)


def _load(name: str) -> dict:
    return json.loads((EVAL / "results" / name).read_text("utf-8"))


def test_compare_reads_v1_files_and_flags_pass_fail(tmp_path: Path) -> None:
    v1 = {
        "run": _load("2026-12-15_review_run.json"),
        "recount": _load("2026-12-15_review_recount.json"),
        "judge": _load("2026-12-15_review_judge.json"),
        "fp": _load("2026-12-16_review_fp.json"),
        "outputs": _load("2026-12-15_review_run_outputs.json"),
    }
    v2_run = {
        "cost_usd": 0.7,
        "over_limit_detected": 2,
        "quote_accuracy_raw": 0.96,
        "quote_accuracy_final": 1.0,
        "preregistered_violations_final": 0,
        "preregistered_violations_raw": 0,
        "extra_violations_final": 0,
        "term_lost_examples_raw": 1,
        "term_lost_examples_final": 0,
        "raw_examples_total": 27,
    }
    v2_judge = {
        "detection_rate": 0.857,
        "v1def_detection_rate": 1.0,
        "false_alarm_rate": 0.25,
        "v1def_false_alarm_rate": 0.5,
        "mean_overall": 4.6,
        "cost_usd": 0.75,
        "improvements_weak": 20,
        "improvements_total": 40,
        "weak_findings_tagged_as_flaw_type": 12,
        "planted_missed_v2": 1,
        "planted_missed_due_to_weak": 1,
    }
    v2 = {
        "run": {"metrics": v2_run},
        "judge": {"metrics": v2_judge, "failures": [{"kind": "missed_flaw_v2"}]},
    }
    result = compare(v1, v2, PILOT)
    m = result.metrics
    assert (m["v1_term_lost_examples"], m["v1_examples_total"]) == (5, 29)
    assert m["v1_false_alarm_rate_corrected"] == 0.5152 and m["v1_quote_accuracy"] == 0.3875
    assert (m["pass_detection"], m["pass_false_alarm"]) == (
        True,
        False,
    )  # 0.857 ≥ 0.85, 0.25 > 0.20
    assert (m["pass_quote_raw"], m["pass_violations"], m["pass_rubric"]) == (True, True, True)
    assert m["v2_cost_usd"] == 1.45 and result.failures == [{"kind": "missed_flaw_v2"}]
