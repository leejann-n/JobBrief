"""E6 갭 파일럿: 일관성 집계, 원응답/보정 구분, 루브릭 judge, 사람 채점 시트(외부 호출 없음)."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from jobbrief.config import get_settings
from jobbrief.eval.gap_consistency import (
    GapPair,
    RecordingLLM,
    RunOutcome,
    load_experiences,
    load_pairs,
    run_gap_consistency_suite,
    run_once,
    summarize,
)
from jobbrief.eval.gap_review import (
    COLUMNS,
    evaluate_review,
    sample_for_review,
    write_review_sheet,
)
from jobbrief.eval.gap_rubric import (
    AXES,
    JudgedOutput,
    RubricScores,
    judge_output,
    load_rubric,
    parse_score,
    run_gap_judge_suite,
    summarize_judged,
)
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.brief import GapAnalysis, GapItem
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.posting import PostingAnalysis, Requirement

GAP_KEY = "채용 담당자의 눈으로"
JUDGE_KEY = "갭 분석 결과를 검수하는"
EVAL_DIR = get_settings().data_dir / "eval"


def _req(name: str, required: bool = True) -> Requirement:
    return Requirement(name=name, category="hard_skill", required=required, evidence_text=name)


def _pair(key: str = "p1", names: tuple[str, ...] = ("Python", "SQL"), **kw) -> GapPair:
    reqs = [_req(n, kw.get("required", True)) for n in names]
    posting = PostingAnalysis(
        company_name="가상전자",
        job_title="분석",
        responsibilities=[],
        requirements=reqs,
        essay_questions=[],
    )
    return GapPair(key=key, posting=posting, company_context="맥락")


EXPS = [Experience(id="exp-01", title="프로젝트", skills=["Python"], source_excerpt="원문")]


def _gap_json(strengths: dict[str, str], ids: list[str] | None = None) -> str:
    ids = ["exp-01"] if ids is None else ids
    return json.dumps(
        {
            "gaps": [
                {
                    "requirement": name,
                    "strength": strength,
                    "evidence_experience_ids": ids,
                    "reasoning": "이유",
                    "suggestion": "보완",
                }
                for name, strength in strengths.items()
            ],
            "fit_summary": "요약",
        },
        ensure_ascii=False,
    )


def test_fixed_pilot_inputs_load() -> None:
    pairs = load_pairs(EVAL_DIR / "gap_pilot")
    assert [len(p.posting.requirements) for p in pairs] == [9, 9, 8]
    assert all(p.source.get("brief_id") for p in pairs)
    assert len(load_experiences(EVAL_DIR / "gap_pilot")) == 6


def test_run_once_records_raw_and_final_separately() -> None:
    # SQL은 근거 ID가 없어서 코드가 none으로 낮춘다 → raw=strong, final=none
    llm = FakeLLMClient({GAP_KEY: _gap_json({"Python": "strong"}, ["exp-01"])})
    pair = _pair(names=("Python",))
    ok = run_once(llm, pair, EXPS, 1)
    assert ok.final == {"Python": "strong"} and ok.raw == {"Python": "strong"} and ok.error is None
    llm2 = FakeLLMClient({GAP_KEY: _gap_json({"Python": "strong"}, [])})
    low = run_once(llm2, pair, EXPS, 1)
    assert low.raw == {"Python": "strong"} and low.final == {"Python": "none"}


def test_missing_optional_requirement_counts_as_missing_vote() -> None:
    pair = _pair(names=("Python", "SQL"))
    pair.posting.requirements[1].required = False
    only_python = _gap_json({"Python": "strong"})
    llm = FakeLLMClient([only_python, only_python])  # 첫 응답 + 누락 재요청도 SQL 없음
    out = run_once(llm, pair, EXPS, 1)
    assert out.error is None and out.final == {"Python": "strong"} and "SQL" not in out.raw
    res = summarize([out, out], [pair], 2)
    assert res.metrics["missing_requirement_runs"] == 2  # (SQL, 실행) 2건


def test_missing_required_requirement_is_a_failed_run_not_hidden() -> None:
    pair = _pair(names=("Python", "SQL"))
    only_python = _gap_json({"Python": "strong"})
    out = run_once(FakeLLMClient([only_python, only_python]), pair, EXPS, 1)
    assert out.error and "GapIncompleteError" in out.error and out.analysis is None
    res = summarize([out], [pair], 1)
    assert res.metrics["runs_failed"] == 1 and any("error" in f for f in res.failures)


def _outcome(pair: str, run: int, final: dict[str, str], raw: dict[str, str] | None = None):
    return RunOutcome(pair=pair, run=run, final=final, raw=raw or final)


def test_summarize_agreement_math() -> None:
    pair = _pair(names=("A", "B"))
    seq_b = ["strong", "strong", "partial", "strong", "none"]  # 최빈 3/5
    outs = [_outcome("p1", i + 1, {"A": "strong", "B": s}) for i, s in enumerate(seq_b)]
    res = summarize(outs, [pair], 5)
    m = res.metrics
    assert m["consistency"] == pytest.approx((1.0 + 0.6) / 2)
    assert m["fully_agree_ratio"] == pytest.approx(0.5)
    assert m["passed"] is False and m["target"] == 0.9
    bad = [f for f in res.failures if f.get("requirement") == "B"]
    assert bad and bad[0]["final_votes"] == {"strong": 3, "partial": 1, "none": 1}


def test_summarize_raw_vs_final_and_code_corrections() -> None:
    pair = _pair(names=("A",))
    # 모델은 매번 strong이라 했지만 2번은 코드가 none으로 낮췄다
    outs = [
        _outcome("p1", 1, {"A": "strong"}, {"A": "strong"}),
        _outcome("p1", 2, {"A": "none"}, {"A": "strong"}),
        _outcome("p1", 3, {"A": "none"}, {"A": "strong"}),
    ]
    m = summarize(outs, [pair], 3).metrics
    assert m["raw_consistency"] == 1.0 and m["consistency"] == pytest.approx(
        2 / 3, abs=1e-4
    )  # 저장은 소수 4자리
    assert m["code_corrections"] == 2


def test_summarize_pair_with_one_successful_run_is_not_scored() -> None:
    pair = _pair(names=("A",))
    res = summarize([_outcome("p1", 1, {"A": "strong"})], [pair], 5)
    assert res.metrics["consistency"] is None and res.metrics["passed"] is None


def test_suite_round_robin_saves_intermediate(tmp_path: Path) -> None:
    pa, pb = _pair("pa", ("AAA",)), _pair("pb", ("BBB",))
    llm = FakeLLMClient({"AAA": _gap_json({"AAA": "strong"}), "BBB": _gap_json({"BBB": "partial"})})
    result, outs = run_gap_consistency_suite(llm, [pa, pb], EXPS, n=3, out_dir=tmp_path)
    assert [o.pair for o in outs] == ["pa", "pb"] * 3
    saved = json.loads((tmp_path / "gap_consistency_runs.json").read_text("utf-8"))
    assert len(saved) == 6
    assert result.metrics["consistency"] == 1.0 and result.metrics["runs"] == 6
    assert any("고정 입력" in n for n in result.notes)


def test_recording_llm_is_transparent() -> None:
    inner = FakeLLMClient({"x": "y"})
    rec = RecordingLLM(inner)
    assert rec.complete("x", "u") == "y" and rec.usage is inner.usage and rec.gap_responses == []


# --- 루브릭 judge -----------------------------------------------------------------------


def _scores_json(score: int = 5) -> str:
    return json.dumps({a: {"score": score, "note": "ok"} for a in AXES})


def _analysis() -> GapAnalysis:
    return GapAnalysis(
        gaps=[
            GapItem(
                requirement="Python",
                strength="strong",
                evidence_experience_ids=["exp-01"],
                reasoning="r",
            )
        ],
        fit_summary="s",
    )


def test_rubric_is_loaded_from_marked_section() -> None:
    text = load_rubric(EVAL_DIR / "rubrics.md")
    assert "정확성 (accuracy)" in text and "과장 없음 (no_exaggeration)" in text
    assert "<!--" not in text and "# 평가 루브릭" not in text


def test_rubric_without_markers_raises(tmp_path: Path) -> None:
    p = tmp_path / "r.md"
    p.write_text("마커 없음", encoding="utf-8")
    with pytest.raises(ValueError, match="구간"):
        load_rubric(p)


def test_judge_output_sees_rubric_experiences_and_result() -> None:
    llm = FakeLLMClient({JUDGE_KEY: _scores_json(4)})
    scores = judge_output(llm, _pair(), EXPS, _analysis(), "앵커문장XYZ")
    assert scores.mean() == 4.0
    _, user = llm.calls[0][0], llm.calls[0][1]
    system = llm.calls[0][0]
    assert "앵커문장XYZ" in system and "원문" in user and "exp-01" in user and "Python" in user


def test_judge_suite_counts_errors_and_means(tmp_path: Path) -> None:
    pair = _pair()
    outs = [RunOutcome(pair="p1", run=i, analysis=_analysis()) for i in (1, 2)]
    outs.append(RunOutcome(pair="p1", run=3, error="boom"))  # 실패한 실행은 채점하지 않는다
    # 두 번째 출력은 점수 6(범위 밖) → 재시도도 실패 → judge 오류
    bad = json.dumps({a: {"score": 6, "note": ""} for a in AXES})
    llm = FakeLLMClient([_scores_json(5), bad, bad])
    res = run_gap_judge_suite(llm, outs, [pair], EXPS, "루브릭", out_dir=tmp_path)
    assert res.metrics["outputs"] == 3 and res.metrics["judged"] == 1
    assert res.metrics["judge_errors"] == 1 and res.metrics["mean_overall"] == 5.0
    assert res.metrics["passed"] is True
    assert any("비보정" in n for n in res.notes)
    assert len(json.loads((tmp_path / "gap_judge_items.json").read_text("utf-8"))) == 2


def test_summarize_judged_flags_low_axes_and_fails_target() -> None:
    low = RubricScores(**{a: {"score": 3, "note": f"{a} 감점"} for a in AXES})
    j = [JudgedOutput(item_id="p1#1", pair="p1", run=1, scores=low)]
    res = summarize_judged(j, 1)
    assert res.metrics["passed"] is False and res.metrics["mean_overall"] == 3.0
    assert sum(1 for f in res.failures if f.get("axis")) == 5


# --- 사람 채점 시트 ----------------------------------------------------------------------


def _review_setup(tmp_path: Path):
    pairs = [_pair("pa", ("Python", "SQL")), _pair("pb", ("Excel",))]
    exps = [
        Experience(
            id="exp-02",
            title="불량 예측",
            actions=["pandas 전처리"],
            results=["정확도 87%"],
            skills=["Python"],
            type="project",
            role="팀장 (4인)",
            period="2024.03 - 2024.06",
            situation="공정 데이터 불량률 문제",
            source_excerpt="랜덤 포레스트 87%",
        )
    ]
    outs = [
        RunOutcome(pair=p.key, run=r, analysis=_analysis(), final={}, raw={})
        for p in pairs
        for r in (1, 2, 3)
    ]
    sheet = tmp_path / "gap_review.csv"
    return pairs, exps, outs, sheet


def test_review_sample_is_one_per_pair_and_deterministic(tmp_path: Path) -> None:
    _, _, outs, _ = _review_setup(tmp_path)
    first, second = sample_for_review(outs), sample_for_review(list(reversed(outs)))
    assert [o.pair for o in first] == ["pa", "pb"]
    assert [(o.pair, o.run) for o in first] == [(o.pair, o.run) for o in second]


def test_review_sheet_has_evidence_context_and_no_judge(tmp_path: Path) -> None:
    pairs, exps, outs, sheet = _review_setup(tmp_path)
    assert write_review_sheet(sheet, sample_for_review(outs), pairs, exps) is True
    raw = sheet.read_text("utf-8-sig")
    assert "judge" not in raw.lower()
    with sheet.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)
    assert reader.fieldnames == COLUMNS and len(rows) == 2
    db = rows[0]["experience_db"]
    for needle in (
        "[exp-02]",
        "불량 예측",
        "pandas 전처리",
        "정확도 87%",
        "랜덤 포레스트 87%",
        "역할: 팀장 (4인)",
        "기간: 2024.03 - 2024.06",
        "상황: 공정 데이터",
        "유형: project",
    ):
        assert needle in db
    assert "Python | 필수" in rows[0]["requirements"] and "Python → strong" in rows[0]["gap_result"]
    sheet.write_text("사람 입력", encoding="utf-8")
    assert write_review_sheet(sheet, [], pairs, exps) is False
    assert sheet.read_text("utf-8") == "사람 입력"


def _fill_sheet(sheet: Path, scores: dict[int, dict[str, str]]) -> None:
    with sheet.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for idx, cells in scores.items():
        rows[idx].update(cells)
    with sheet.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)


def _all(score: int) -> dict[str, str]:
    return {f"human_{a}": str(score) for a in AXES}


def test_review_aggregates_and_compares_with_judge(tmp_path: Path) -> None:
    pairs, exps, outs, sheet = _review_setup(tmp_path)
    sample = sample_for_review(outs)
    write_review_sheet(sheet, sample, pairs, exps)
    _fill_sheet(sheet, {0: _all(5)})  # 두 번째 행은 비워 둔다
    first_id = f"{sample[0].pair}#{sample[0].run}"
    judge = [{"item_id": first_id, "scores": {a: {"score": 4, "note": ""} for a in AXES}}]
    res = evaluate_review(sheet, judge)
    m = res.metrics
    assert m["human_items"] == 1 and m["mean_overall"] == 5.0 and m["passed"] is True
    assert m["judge_compared_items"] == 1 and m["judge_mean_abs_diff_accuracy"] == 1.0
    assert all("judge" not in c for c in COLUMNS)


def test_review_rejects_partial_and_out_of_range(tmp_path: Path) -> None:
    pairs, exps, outs, sheet = _review_setup(tmp_path)
    write_review_sheet(sheet, sample_for_review(outs), pairs, exps)
    _fill_sheet(sheet, {0: {"human_accuracy": "5"}})
    with pytest.raises(ValueError, match="모두 채워야"):
        evaluate_review(sheet)
    _fill_sheet(sheet, {0: _all(6)})
    with pytest.raises(ValueError, match="1~5"):
        evaluate_review(sheet)


# --- NA(해당 없는 축) ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"), [("NA", "NA"), (" na ", "NA"), ("N/A", "NA"), ("4", 4), (5, 5), (" 1", 1)]
)
def test_parse_score_accepts_na_and_ints(raw, expected) -> None:
    assert parse_score(raw) == expected


@pytest.mark.parametrize("bad", [0, 6, "abc", "", None, True, 3.5, "NA!"])
def test_parse_score_rejects_everything_else(bad) -> None:
    with pytest.raises(ValueError, match="NA"):
        parse_score(bad)


def _scores(**axes) -> dict:
    base = {a: {"score": 5, "note": ""} for a in AXES}
    base.update({a: {"score": v, "note": "x"} for a, v in axes.items()})
    return base


def test_rubric_scores_mean_excludes_na_and_all_na_is_none() -> None:
    s = RubricScores(**_scores(actionability="NA", accuracy=3))
    assert s.mean() == pytest.approx((3 + 5 + 5 + 5) / 4)
    assert RubricScores(**_scores(**dict.fromkeys(AXES, "NA"))).mean() is None
    with pytest.raises(ValueError):
        RubricScores(**_scores(accuracy=0))


def test_judge_accepts_na_in_json_and_reports_counts(tmp_path: Path) -> None:
    pair = _pair()
    outs = [RunOutcome(pair="p1", run=i, analysis=_analysis()) for i in (1, 2, 3)]
    na_act = json.dumps(_scores(actionability="NA"))
    low_act = json.dumps(_scores(actionability=3))
    all_na = json.dumps(_scores(**dict.fromkeys(AXES, "NA")))
    llm = FakeLLMClient([na_act, low_act, all_na])
    res = run_gap_judge_suite(llm, outs, [pair], EXPS, "루브릭", out_dir=tmp_path)
    m = res.metrics
    assert m["judged"] == 3 and m["judge_errors"] == 0
    assert m["na_actionability"] == 2 and m["na_accuracy"] == 1 and m["items_all_na"] == 1
    assert m["mean_actionability"] == 3.0 and m["mean_accuracy"] == 5.0
    # 전체 평균 = 항목 평균(NA 제외)의 평균: 첫 항목 5.0, 둘째 (5*4+3)/5=4.6, 셋째는 제외
    assert m["mean_overall"] == pytest.approx((5.0 + 4.6) / 2, abs=1e-3)
    assert res.breakdown["쌍별 평균(5축, NA 제외)"]["p1"] == pytest.approx(4.8, abs=1e-3)
    assert not any(f.get("score") == "NA" for f in res.failures)  # NA는 감점 목록에 안 들어간다


def test_review_accepts_na_and_excludes_it_from_means(tmp_path: Path) -> None:
    pairs, exps, outs, sheet = _review_setup(tmp_path)
    sample = sample_for_review(outs)
    write_review_sheet(sheet, sample, pairs, exps)
    _fill_sheet(sheet, {0: {**_all(5), "human_actionability": "na", "human_accuracy": "3"}})
    first_id = f"{sample[0].pair}#{sample[0].run}"
    judge = [
        {
            "item_id": first_id,
            "scores": {a: {"score": "NA" if a == "evidence" else 4, "note": ""} for a in AXES},
        }
    ]
    m = evaluate_review(sheet, judge).metrics
    assert m["human_items"] == 1 and m["na_actionability"] == 1 and m["na_evidence"] == 0
    assert m["mean_actionability"] is None and m["mean_accuracy"] == 3.0
    assert m["mean_overall"] == pytest.approx((3 + 5 + 5 + 5) / 4)
    assert m["judge_mean_abs_diff_accuracy"] == 1.0
    assert m["judge_mean_abs_diff_evidence"] is None  # judge가 NA면 비교하지 않는다
    assert m["judge_mean_abs_diff_actionability"] is None  # 사람이 NA면 비교하지 않는다


def test_review_blank_is_not_na_and_all_na_item_is_excluded(tmp_path: Path) -> None:
    pairs, exps, outs, sheet = _review_setup(tmp_path)
    write_review_sheet(sheet, sample_for_review(outs), pairs, exps)
    _fill_sheet(sheet, {0: {**_all(5), "human_coverage": ""}})  # 빈 칸은 NA가 아니라 누락이다
    with pytest.raises(ValueError, match="NA"):
        evaluate_review(sheet)
    _fill_sheet(sheet, {0: {f"human_{a}": "NA" for a in AXES}, 1: _all(4)})
    m = evaluate_review(sheet).metrics
    assert m["human_items"] == 2 and m["items_all_na"] == 1 and m["mean_overall"] == 4.0
