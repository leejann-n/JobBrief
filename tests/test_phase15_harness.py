"""Phase 15 평가 도구의 무료 테스트(가짜 LLM): E9-b2, J6 질문 생성·시트·판정."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from jobbrief.eval.mock_e9 import load_fixtures
from jobbrief.eval.phase15 import (
    B2_LINE,
    analyze_c4,
    analyze_j6,
    build_sheet,
    human_sample,
    load_demo_briefs,
    prompt_is_v1_plus_registered_line,
    run_b2,
    run_questions,
)
from test_interview import _full_set, _llm, _review_payload

ROOT = Path(__file__).resolve().parents[1]
LONG = ["저는 불량률을 12%에서 4%로 줄였습니다.", "했습니다."]


def test_b2_runs_48_reviews_and_records_first_response_and_retry(tmp_path: Path) -> None:
    bad = _review_payload(structure_suggestion=LONG)
    llm = _llm(bad, *[_review_payload()] * 48)  # 첫 건만 걸리고 재요청에서 풀린다
    rows = run_b2(load_fixtures(ROOT), llm, tmp_path / "b2.json")
    assert len(rows) == 48
    assert rows[0]["retried"] and rows[0]["first_warnings"] and not rows[0]["c4_warnings"]
    assert not rows[1]["retried"] and not rows[1]["first_warnings"]
    out = analyze_c4(rows)
    assert out["verdict"] == "충족" and out["retries"] == 1 and out["first_warned"] == 1
    assert analyze_c4(rows[:47])["verdict"] == "미정"


def test_registered_prompt_is_checked() -> None:
    text = (ROOT / "prompts/interview/answer_reviewer.md").read_text("utf-8")
    assert B2_LINE in text and prompt_is_v1_plus_registered_line(text)
    assert not prompt_is_v1_plus_registered_line(text + "\n한 줄 더")


@pytest.fixture(scope="module")
def sets(tmp_path_factory: pytest.TempPathFactory) -> list[dict]:
    payload = {"questions": _full_set()}
    briefs = load_demo_briefs(ROOT)
    out = tmp_path_factory.mktemp("p15") / "questions.json"
    # 분류가 모자라면 1회 재요청하므로 세트당 2개를 넉넉히 넣는다
    return run_questions(briefs, ROOT, _llm(*[payload] * 8), out)


def test_questions_are_two_sets_per_demo_brief(sets: list[dict]) -> None:
    assert [(s["brief"], s["rep"]) for s in sets] == [(0, 1), (1, 1), (0, 2), (1, 2)]
    assert all(s["questions"] for s in sets)


def test_sample_alternates_sets_and_prefers_premise_questions() -> None:
    def make(n: int, premise: int) -> dict:
        texts = [
            f"{n}-{i} 모델을 만드셨는데?" if i < premise else f"{n}-{i} 질문?" for i in range(9)
        ]
        return {"questions": [{"id": f"iq-{i:02d}", "question": t} for i, t in enumerate(texts)]}

    picked = human_sample([make(n, 3) for n in range(4)])
    assert len(picked) == 15
    assert [p["set"] for p in picked[:4]] == [0, 1, 2, 3]
    assert all("만드셨는데" in p["question"] for p in picked[:12])
    assert not any("만드셨는데" in p["question"] for p in picked[12:])


def test_sheet_hides_warnings_and_verdict_needs_every_human_answer(
    sets: list[dict], tmp_path: Path
) -> None:
    paths = build_sheet(sets, ROOT, tmp_path)
    with paths["sheet"].open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 15
    assert list(rows[0]) == ["no", "question", "기준 경험", "premise_yes_no"]
    assert "경고" not in paths["sheet"].read_text("utf-8-sig")
    basis = rows[0]["기준 경험"].splitlines()
    assert len(basis) == 6 and {r["기준 경험"] for r in rows} == {rows[0]["기준 경험"]}
    for part in ("산업공학", "2021.03 - 2025.02", "팀장 (4인)", "87%", "40%", "12회", "820"):
        assert part in rows[0]["기준 경험"]
    assert paths["experiences"].exists()

    def answered(values: list[str]) -> Path:
        path = tmp_path / "human.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            for row, value in zip(rows, values, strict=True):
                writer.writerow(row | {"premise_yes_no": value})
        return path

    assert analyze_j6(answered(["아니오"] * 15), sets, paths["map"])["verdict"] == "충족"
    assert analyze_j6(answered(["예"] + ["아니오"] * 14), sets, paths["map"])["verdict"] == "미충족"
    assert analyze_j6(answered([""] + ["예"] * 14), sets, paths["map"])["verdict"] == "미정"
