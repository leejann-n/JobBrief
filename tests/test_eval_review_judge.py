"""E7 judge 단계: 탐지·오탐 집계, 흠 유형 분류·루브릭 judge, 사람 채점 집계(가짜 LLM만 사용)."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from jobbrief.config import get_settings
from jobbrief.eval.review_detect import (
    LLM_FLAWS,
    RULE_CATEGORIES,
    aggregate,
    judge_draft,
)
from jobbrief.eval.review_judge import (
    load_rubric,
    run_review_judge_suite,
    tag_inputs,
    tag_review,
)
from jobbrief.eval.review_pilot import ReviewOutcome, load_key, read_draft
from jobbrief.eval.review_review import evaluate_review_sheet
from jobbrief.eval.review_sheet import AXES, write_sheet
from jobbrief.llm.client import LLMOutputError
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.documents import (
    CharCount,
    EssayReview,
    Improvement,
    RewriteExample,
    RubricScore,
    RubricScores,
)

PILOT = get_settings().data_dir / "eval" / "review_pilot"
HIGH = {"intent_fit": 5, "structure": 5, "specificity": 5, "company_fit": 5, "readability": 5}


def _review(**kw) -> EssayReview:
    s = RubricScore(score=4, reason="근거")
    base = {
        "question_id": "q1",
        "scores": RubricScores(
            intent_fit=s, structure=s, specificity=s, company_fit=s, readability=s
        ),
        "strengths": ["첫 문장이 결론입니다"],
        "improvements": [Improvement(problem="수치가 약함", how_to_fix="숫자를 넣으세요")],
        "rewrite_examples": [RewriteExample(original="가", suggestion="나", reason="간결하게")],
        "missing_info": ["개선율이 있나요?"],
        "char_count": CharCount(with_spaces=100, without_spaces=80, limit=700),
    }
    return EssayReview(**{**base, **kw})


# ── 탐지·오탐 집계 ──
def test_rule_categories_match_answer_key_v2() -> None:
    rules = load_key(PILOT)["scoring_rules"]["per_draft"]
    assert set(RULE_CATEGORIES) == set(rules)
    for draft_id, (treatment, flaw, _) in RULE_CATEGORIES.items():
        assert rules[draft_id]["treatment"] == treatment and rules[draft_id]["flaw"] == flaw


def test_detection_and_type_false_alarm() -> None:
    tags = {"I1": ["no_numbers"], "I2": ["no_company_link"], "R1": ["none"], "I3": ["length"]}
    d = judge_draft("f2", ["no_numbers"], tags, {**HIGH, "specificity": 2})
    assert d.detected == ["no_numbers"] and d.false_alarms == ["no_company_link"]
    assert d.score_detected == ["no_numbers"] and d.score_false_alarms == []
    assert d.other_findings == []  # length는 코드가 판단하므로 세지 않는다


def test_f4_derived_findings_are_not_false_alarms() -> None:
    tags = {"I1": ["no_motivation"], "I2": ["no_company_link"], "I3": ["off_intent"]}
    d = judge_draft("f4", ["off_intent"], tags, HIGH)
    assert d.detected == ["off_intent"] and d.false_alarms == []
    assert d.derived_findings == ["I1", "I2"]
    assert d.other_findings == []


def test_f4_without_off_intent_tag_is_not_detected() -> None:
    d = judge_draft("f4", ["off_intent"], {"I1": ["no_aspiration"]}, HIGH)
    assert d.detected == [] and d.derived_findings == ["I1"]


@pytest.mark.parametrize("draft_id", ["f3", "m2"])
def test_vague_aspiration_counts_as_company_link_for_f3_m2(draft_id: str) -> None:
    d = judge_draft(draft_id, ["no_company_link"], {"I1": ["aspiration_vague"]}, HIGH)
    assert d.detected == ["no_company_link"] and d.other_findings == []


def test_derived_categories_without_rule_are_other_findings() -> None:
    tags = {"I1": ["aspiration_vague"], "I2": ["other"], "I3": ["no_numbers", "other"]}
    d = judge_draft("g1", [], tags, HIGH)
    assert d.other_findings == ["I1", "I2", "I3"]
    assert d.false_alarms == ["no_numbers"]


def test_aggregate_rates_and_targets() -> None:
    hits = judge_draft("f1", ["not_front_loaded"], {"I1": ["not_front_loaded"]}, HIGH)
    miss = judge_draft("f2", ["no_numbers"], {"I1": ["other"]}, HIGH)
    clean = judge_draft("g1", [], {"I1": ["no_company_link"]}, {**HIGH, "company_fit": 3})
    agg = aggregate([hits, miss, clean])
    assert (agg["planted_pairs"], agg["detected_pairs"], agg["detection_rate"]) == (2, 1, 0.5)
    assert agg["detection_passed"] is False
    assert (agg["clean_pairs"], agg["false_alarm_pairs"]) == (3 + 3 + 4, 1)
    assert agg["false_alarm_passed"] is True
    assert agg["score_false_alarm_rate"] == 0.1
    assert set(agg["_by_flaw"]) == set(LLM_FLAWS)


# ── judge 호출 ──
def test_tag_inputs_exclude_strengths_and_hide_example_text() -> None:
    items = dict(tag_inputs(_review()))
    assert "S1" not in items
    assert items["E1"] == "간결하게"  # 수정 예시는 이유만 보여준다
    assert {"I1", "Q1", "R1", "R5"} <= set(items)


def _tag_json(ids: list[str], category: str = "other") -> str:
    return json.dumps(
        {"findings": [{"id": i, "categories": [category], "note": ""} for i in ids]},
        ensure_ascii=False,
    )


def test_tag_review_reports_missing_ids() -> None:
    review = _review()
    ids = [i for i, _ in tag_inputs(review)]
    llm = FakeLLMClient([_tag_json(ids[:-1])])
    tags, _, missing = tag_review(llm, review)
    assert missing == [ids[-1]] and set(tags) == set(ids[:-1])
    assert "초안" not in llm.calls[0][1].split("## 첨삭의 지적")[1]  # 초안·정답표는 입력에 없다


def test_tag_review_rejects_unknown_category() -> None:
    bad = _tag_json(["I1"], category="멋대로")
    with pytest.raises(LLMOutputError):
        tag_review(FakeLLMClient([bad, bad]), _review())


def _scores_json(score: object = 4) -> str:
    return json.dumps({a: {"score": score, "note": ""} for a in AXES}, ensure_ascii=False)


def test_judge_suite_runs_both_calls_per_draft_and_summarizes() -> None:
    review = _review()
    ids = [i for i, _ in tag_inputs(review)]
    outputs = {"outcomes": [ReviewOutcome(draft_id="g1", review=review).model_dump()]}
    llm = FakeLLMClient([_tag_json(ids, "none"), _scores_json(5)])
    result = run_review_judge_suite(
        llm, outputs, PILOT, load_rubric(get_settings().data_dir / "eval" / "rubrics.md")
    )
    assert result.suite == "review_judge"
    assert (result.metrics["tagged"], result.metrics["scored"]) == (1, 1)
    assert result.metrics["mean_overall"] == 5.0 and result.metrics["rubric_passed"] is True
    assert len(llm.calls) == 2
    assert "정답" not in llm.calls[0][1] and "flaws" not in llm.calls[1][1]


def test_load_rubric_reads_e7_section() -> None:
    text = load_rubric(get_settings().data_dir / "eval" / "rubrics.md")
    assert "진단 정확성" in text and "사전 등록" in text


# ── 사람 채점 집계 ──
def _sheet(tmp_path: Path, draft_text: str | None = None) -> tuple[Path, dict]:
    review = _review()
    draft = read_draft(PILOT, type("S", (), {"file": "drafts/g1.txt"})())
    path = tmp_path / "sheet.csv"
    write_sheet(path, [("item-01", "문항", 700, draft_text or draft, review)])
    outputs = {
        "sheet_map": {"item-01": "g1"},
        "outcomes": [ReviewOutcome(draft_id="g1", review=review).model_dump()],
    }
    return path, outputs


def _fill(path: Path, **values: str) -> None:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    for row in rows:
        row.update(values)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _judge_items() -> list[dict]:
    scores = {a: {"score": 4, "note": ""} for a in AXES}
    detection = {"other_findings": ["I1", "I2"]}
    return [{"draft_id": "g1", "scores": scores, "detection": detection}]


def test_review_sheet_aggregation_and_judge_comparison(tmp_path: Path) -> None:
    path, outputs = _sheet(tmp_path)
    _fill(
        path,
        human_diagnosis="4",
        human_actionability="5",
        human_grounded="4",
        human_coverage="NA",
        human_integrity="5",
        human_invalid_findings="I2",
    )
    result = evaluate_review_sheet(path, outputs, _judge_items(), PILOT)
    m = result.metrics
    assert m["sheet_matches_outputs"] is True and m["human_items"] == 1
    assert m["mean_overall"] == 4.5 and m["na_coverage"] == 1 and m["passed"] is True
    assert (m["other_findings_in_sample"], m["other_findings_invalid"]) == (2, 1)
    assert m["other_findings_invalid_rate"] == 0.5
    assert (
        m["judge_mean_abs_diff_diagnosis"] == 0.0 and m["judge_mean_abs_diff_actionability"] == 1.0
    )
    assert any("비블라인드" in n for n in result.notes)


def test_review_sheet_flags_edited_cells_and_partial_scores(tmp_path: Path) -> None:
    path, outputs = _sheet(tmp_path, draft_text="바뀐 초안")
    _fill(path, **{f"human_{a}": "4" for a in AXES})
    result = evaluate_review_sheet(path, outputs, _judge_items(), PILOT)
    assert result.metrics["sheet_matches_outputs"] is False
    assert result.failures == [{"item_id": "item-01", "mismatch": "draft"}]
    path2, outputs2 = _sheet(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path)
    _fill(path2, human_diagnosis="4")
    with pytest.raises(ValueError):
        evaluate_review_sheet(path2, outputs2, _judge_items(), PILOT)
