"""E9 평가 도구 무료 테스트: 동결 입력 읽기, 첫 반응·종단 세션·피드백 실행(가짜 LLM), 분석, 시트."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from jobbrief.eval.mock_e9 import (
    AXES,
    V2_LINE,
    first_reaction,
    load_fixtures,
    project_cost,
    run_a,
    run_b,
    run_session,
    v2_prompt_is_v1_plus_registered_line,
)
from jobbrief.eval_analysis.e9 import (
    build_sheet,
    code_checks,
    human_results,
    overall_verdict,
    q3,
    q5,
    reaction_summary,
    sheet_report,
    v2_result,
)
from jobbrief.interview.mock_select import select_questions
from test_interview import _llm, _move, _review_payload

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def fx():  # type: ignore[no-untyped-def]
    return load_fixtures(ROOT)


def test_frozen_inputs_match_the_demo_set_and_selection(fx) -> None:  # type: ignore[no-untyped-def]
    inputs = fx.inputs
    assert inputs["frozen"] is True and inputs["authored_by"] == "claude"
    assert [q.id for q in fx.questions] == [i["question_id"] for i in inputs["items"]]
    assert len(fx.questions) == 8
    assert [q.id for q in select_questions(fx.questions, 5)] == inputs["e9c"]["question_ids"]
    for item in inputs["items"]:
        assert 360 <= len(item["good"]["text"]) <= 450  # 피드백 분량 기준(60~90초)에 맞춘 길이
        primary = [d for d in item["weak"]["defects"] if d["role"] == "primary"]
        assert len(primary) == 1  # 질문당 primary 결함은 정확히 1개
    codes = {
        i["question_id"]: next(d["code"] for d in i["weak"]["defects"] if d["role"] == "primary")
        for i in inputs["items"]
    }
    assert {c for q, c in codes.items() if q in ("iq-04", "iq-05", "iq-13")} == {"R"}
    assert {c for q, c in codes.items() if q in ("iq-02", "iq-07", "iq-08")} == {"U"}
    assert {c for q, c in codes.items() if q in ("iq-01", "iq-10")} == {"N"}


def test_first_reaction_records_follow_up_and_checks(fx) -> None:  # type: ignore[no-untyped-def]
    llm = _llm(_move("follow_up", "수치로는 얼마였는지 말씀해 주시겠어요?"))
    row = first_reaction(fx, "iq-01", "weak", llm, round_no=1)
    assert row["outcome"] == "follow_up" and row["c3_violations"] == []
    assert row["raw_move"]["action"] == "follow_up" and row["c2_prepared_ok"] is True
    bad = first_reaction(fx, "iq-01", "good", _llm(_move("follow_up", "훌륭합니다.")), round_no=1)
    assert any("평가어" in v for v in bad["c3_violations"])


def test_first_reaction_next_question_is_the_prepared_sentence_and_last_ends(fx) -> None:  # type: ignore[no-untyped-def]
    row = first_reaction(fx, "iq-01", "good", _llm(_move("next_question")), round_no=1)
    assert row["outcome"] == "question" and row["c2_prepared_ok"] is True
    last = first_reaction(fx, "iq-13", "good", _llm(_move("next_question")), round_no=1)
    assert last["outcome"] == "end"  # 마지막 질문 뒤에는 넘어갈 질문이 없다


def test_run_a_is_resumable_and_never_recalls_finished_rows(fx, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    out = tmp_path / "a.json"
    llm = _llm(*[_move("next_question")] * 48)
    rows = run_a(fx, llm, out)
    assert len(rows) == 48 and len(llm.calls) == 48
    assert {(r["round"], r["kind"]) for r in rows} == {
        (i, k) for i in (1, 2, 3) for k in ("weak", "good")
    }
    again = _llm()  # 응답이 없는 LLM: 호출되면 실패한다
    assert len(run_a(fx, again, out)) == 48 and again.calls == []


def test_run_session_scripted_personas_follow_the_frozen_answers(fx) -> None:  # type: ignore[no-untyped-def]
    llm = _llm(*[_move("next_question")] * 5, *[_review_payload()] * 5)
    result = run_session(fx, "good", llm)
    texts = [t["text"] for t in result["record"]["turns"] if t["speaker"] == "candidate"]
    assert texts == [
        i["good"]["text"]
        for i in fx.inputs["items"]
        if i["question_id"] in fx.inputs["e9c"]["question_ids"]
    ]
    assert result["record"]["summary"]["answered"] == 5 and len(result["interviewer_calls"]) == 5
    assert (result["c1_violations"], result["c2_violations"], result["c3_violations"]) == (
        [],
        [],
        {},
    )

    follow = fx.inputs["e9c"]["followup_answers"]["weak"]
    llm2 = _llm(
        _move("follow_up", "더 말씀해 주세요."),
        *[_move("next_question")] * 5,
        *[_review_payload()] * 5,
    )
    weak = run_session(fx, "weak", llm2)
    assert follow in [t["text"] for t in weak["record"]["turns"] if t["speaker"] == "candidate"]


def test_run_b_collects_scores_and_structure_warnings(fx, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    bad = _review_payload(
        structure_suggestion=["저는 불량률을 12%에서 4%로 줄였습니다.", "했습니다."]
    )
    llm = _llm(bad, bad, *[_review_payload()] * 47)  # 첫 건은 재요청에도 그대로
    rows = run_b(fx, llm, tmp_path / "b.json")
    assert len(rows) == 48 and set(rows[0]["scores"]) == set(AXES)
    assert rows[0]["c4_warnings"] and not rows[1]["c4_warnings"]


def _b_rows(good: int, weak: int, spread: int = 0) -> list[dict]:
    rows = []
    for rep in (1, 2, 3):
        for qid in ("iq-01", "iq-02"):
            for kind, base in (("good", good), ("weak", weak)):
                scores = {a: base + (spread if rep == 3 and a == "delivery" else 0) for a in AXES}
                rows.append(
                    {
                        "rep": rep,
                        "question_id": qid,
                        "kind": kind,
                        "scores": scores,
                        "c4_warnings": [],
                    }
                )
    return rows


def test_q3_counts_pairs_and_consistency() -> None:
    ok = q3(_b_rows(4, 2))
    assert ok["good_higher_pairs"] == 2 and ok["consistent_ratio"] == 1.0
    assert q3(_b_rows(4, 4))["good_higher_pairs"] == 0
    assert q3(_b_rows(4, 2, spread=2))["consistent_ratio"] < 1.0  # 최대−최소가 2면 일관적이지 않다


def test_q5_and_code_checks_aggregate_both_runs() -> None:
    a = [
        {
            "round": 1,
            "question_id": "iq-01",
            "kind": "weak",
            "seconds": 3.0,
            "c3_violations": ["길이"],
            "c2_prepared_ok": True,
        },
        {
            "round": 1,
            "question_id": "iq-02",
            "kind": "good",
            "seconds": 5.0,
            "c3_violations": [],
            "c2_prepared_ok": False,
        },
    ]
    session = {
        "persona": "good",
        "interviewer_calls": [{"seconds": 30.0}],
        "c1_violations": [],
        "c2_violations": [],
        "c3_violations": {},
        "c4_warnings": {},
    }
    p = q5(a, [session])
    assert p["n"] == 3 and p["p50"] == 5.0 and p["p95"] == 30.0 and p["met"] is False
    checks = code_checks(a, [], [session])
    assert (
        checks["C3"]["count"] == 1
        and checks["C2"]["violations"] == ["iq-02"]
        and not checks["C2"]["met"]
    )
    assert checks["C1"]["met"] and checks["C4"]["met"]


def test_project_cost_flags_a_30_percent_miss() -> None:
    probe = {"reactions": [{"cost": 0.0104}] * 3, "review": {"cost": 0.0708}}
    ok = project_cost(probe)
    assert ok["within_30_percent"] and 4.5 < ok["projected_total"] < 5.5
    pricey = project_cost({"reactions": [{"cost": 0.02}] * 3, "review": {"cost": 0.12}})
    assert not pricey["within_30_percent"] and pricey["ratio_to_registered"] > 1.3


def _a_rows(fx) -> list[dict]:  # type: ignore[no-untyped-def]
    rows = []
    for round_no in (1, 2, 3):
        for item in fx.inputs["items"]:
            for kind in ("weak", "good"):
                follow = "수치를 말씀해 주세요." if kind == "weak" else ""
                rows.append(
                    {
                        "round": round_no,
                        "question_id": item["question_id"],
                        "kind": kind,
                        "answer": item[kind]["text"],
                        "follow_up": follow,
                        "outcome": "follow_up" if follow else "question",
                        "seconds": 4.0,
                        "c3_violations": [],
                        "c2_prepared_ok": True,
                        "raw_move": {},
                    }
                )
    return rows


def test_sheet_hides_labels_and_defects_for_good_rows_and_prefills_no_follow_up(
    fx, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    paths = build_sheet(_a_rows(fx), fx.inputs, tmp_path)
    with paths["sheet"].open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 16 and rows[0]["번호"] == "s01"
    assert list(rows[0])[:4] == ["번호", "질문", "답변", "꼬리 질문"]
    mapping = json.loads(paths["map"].read_text("utf-8"))
    for row in rows:
        kind = mapping[row["번호"]]["kind"]
        assert bool(row["primary 결함(약한 답변만)"]) == (
            kind == "weak"
        )  # 좋은 답변 행에는 라벨이 없다
        assert "weak" not in "".join(row.values()) and "good" not in "".join(row.values())
        if kind == "good":
            assert row["(a)"] == "아니오" and "규칙으로 채움" in row["메모"]  # 꼬리 질문 없음
        else:
            assert row["(a)"] == "" and row["(b)"] == ""  # 사람이 채운다


def test_v2_prompt_is_exactly_v1_plus_the_registered_line() -> None:
    text = (ROOT / "prompts/interview/mock_interviewer.md").read_bytes().decode("utf-8")
    assert v2_prompt_is_v1_plus_registered_line(text)
    assert not v2_prompt_is_v1_plus_registered_line(text.replace(V2_LINE + "\n", ""))  # 줄 없음
    assert not v2_prompt_is_v1_plus_registered_line(text.replace("면접관입니다", "면접관 입니다"))
    assert not v2_prompt_is_v1_plus_registered_line(text + V2_LINE + "\n")  # 두 번 들어감


def test_v2_result_needs_all_48_reactions_and_zero_violations(fx) -> None:  # type: ignore[no-untyped-def]
    rows = _a_rows(fx)
    ok = v2_result(rows)
    assert ok["verdict"] == "C3 충족(v2, E9-a 한정)" and ok["n_follow_ups"] == 24
    rows[0] = {**rows[0], "c3_violations": ["물음표 2개 > 1개"]}
    assert v2_result(rows)["verdict"] == "C3 미충족(v2)"
    assert (
        v2_result(rows[:47])["verdict"] == "C3 미충족(v2)"
    )  # 건수가 모자라면 충족으로 세지 않는다


def test_sheet_report_keeps_human_claude_and_rule_apart(fx, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    paths = build_sheet(_a_rows(fx), fx.inputs, tmp_path)
    mapping = json.loads(paths["map"].read_text("utf-8"))
    with paths["sheet"].open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for i, row in enumerate(rows):
        weak = mapping[row["번호"]]["kind"] == "weak"
        row["(a)"] = row["(a)"] or ("예" if weak else "아니오")
        row["(b)"] = "예" if i == 0 else "아니오"
        row["judged_by"] = "human" if i < 4 else ("rule" if i == 4 else "claude")
    with paths["sheet"].open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    r23 = [
        {"kind": "weak", "a": "예", "any_defect": "예", "b": "아니오", "judged_by": "claude"},
        {"kind": "good", "a": "아니오", "any_defect": "", "b": "아니오", "judged_by": "claude"},
    ]
    report = sheet_report(paths["sheet"], mapping, r23)
    assert report["judged_by_counts"] == {"human": 4, "rule": 1, "claude": 11}
    assert report["human_n"] == 4 and report["verdict_for_Q1_Q2_Q4"] == "미정(사람 판정 4/16)"
    human = report["a_human_only"]
    assert human["Q1"]["n"] + human["Q2"]["n"] == 4 and human["Q4"]["violations"] == 1
    assert report["b_all_16_auxiliary"]["Q4"]["n"] == 16  # 보조 묶음은 16건 전체
    assert report["c_r23_claude_auxiliary"]["weak_n"] == 1
    checks = {k: {"met": k not in ("C3", "C4")} for k in ("C1", "C2", "C3", "C4")}
    verdict = overall_verdict(checks, {"met": True}, {"met": True}, report)
    assert verdict == "미정 — 달성 불가(C3·C4 미충족), Q1·Q2·Q4 사람 판정 4/16"


def test_human_results_apply_the_registered_rules(fx, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    paths = build_sheet(_a_rows(fx), fx.inputs, tmp_path)
    mapping = json.loads(paths["map"].read_text("utf-8"))
    with paths["sheet"].open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for i, row in enumerate(rows):
        if mapping[row["번호"]]["kind"] == "weak":
            row["(a)"] = "예" if i % 8 else "아니오"  # 약한 답변 8건 중 7건 이상 겨냥
            row["(b)"] = "아니오"
    with paths["sheet"].open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    out = human_results(paths["sheet"], mapping)
    assert out["Q1"]["n"] == 8 and out["Q1"]["k"] >= 7 and out["Q1"]["met"]
    assert (
        out["Q2"]["k"] == 8
        and out["Q2"]["met"]
        and out["Q4"]["violations"] == 0
        and out["Q4"]["met"]
    )
    low, high = out["Q1"]["wilson"]
    assert 0 < low < out["Q1"]["rate"] <= high <= 1
    assert reaction_summary(_a_rows(fx))["weak"]["follow_up"] == 24
