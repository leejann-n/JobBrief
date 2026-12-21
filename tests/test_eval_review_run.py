"""E7 첨삭 파일럿 실행기: 규칙 검사, 실행·집계, 사람 채점 시트(FakeLLM, 외부 호출 없음)."""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

import pytest

from jobbrief.config import get_settings
from jobbrief.eval.review_pilot import (
    DraftSpec,
    ReviewOutcome,
    ensure_interpretations,
    load_input,
    load_key,
    load_specs,
    read_draft,
    run_one,
    summarize,
)
from jobbrief.eval.review_rules import (
    KIND_INVENTED_NUMBER,
    KIND_ORIGINAL_MISSING,
    KIND_QUOTE_MISSING,
    KIND_SUGGESTION_LONG,
    KIND_TOO_MANY,
    KIND_WORDING_LONG,
    Violation,
    check_final,
    check_raw,
    quotes_in,
)
from jobbrief.eval.review_sheet import (
    COLUMNS,
    format_review,
    list_findings,
    sample_for_sheet,
    write_sheet,
)
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.documents import (
    CharCount,
    EssayReview,
    Improvement,
    QuestionInterpretation,
    RewriteExample,
    RubricScore,
    RubricScores,
)

PILOT = get_settings().data_dir / "eval" / "review_pilot"
DRAFT = (
    "저는 4인 팀의 팀장으로 불량 예측 모델을 만들어 정확도 87%를 달성했습니다. "
    "기존 수작업 점검 대비 탐지 시간을 40% 단축했습니다."
)


def _scores() -> RubricScores:
    s = RubricScore(score=4, reason="근거")
    return RubricScores(intent_fit=s, structure=s, specificity=s, company_fit=s, readability=s)


def _review(**kw) -> EssayReview:
    base = {
        "question_id": "q1",
        "scores": _scores(),
        "strengths": ["첫 문장이 결론입니다"],
        "improvements": [Improvement(problem="회사 연결이 약함", how_to_fix="직무와 연결하세요")],
        "rewrite_examples": [],
        "missing_info": [],
        "char_count": CharCount(with_spaces=100, without_spaces=80, limit=700),
    }
    return EssayReview(**{**base, **kw})


def _example(
    original: str = "정확도 87%를 달성했습니다", suggestion: str = "정확도 87%를 냈습니다"
):
    return RewriteExample(original=original, suggestion=suggestion, reason="간결")


def _response(examples: list[dict] | None = None) -> str:
    score = {"score": 4, "reason": "근거"}
    return json.dumps(
        {
            "scores": {
                k: score
                for k in ("intent_fit", "structure", "specificity", "company_fit", "readability")
            },
            "strengths": ["좋은 점"],
            "improvements": [{"problem": "문제", "how_to_fix": "고치세요", "severity": "weak"}],
            "rewrite_examples": examples or [],
            "missing_info": [],
        },
        ensure_ascii=False,
    )


# ── 규칙 검사 ──
def test_quotes_in_skips_short_terms_and_splits_ellipsis() -> None:
    text = "'두괄식'으로 쓰고 \"정확도 87%를 달성했습니다…탐지 시간을 40% 단축\"처럼 쓰세요"
    assert quotes_in(text) == ["정확도 87%를 달성했습니다", "탐지 시간을 40% 단축"]


def test_clean_review_has_no_violations() -> None:
    review = _review(rewrite_examples=[_example()])
    assert check_final(review, DRAFT) == ([], 0)


def test_example_violations_in_raw_response() -> None:
    examples = [_example(), _example(), _example(), _example()]
    assert [v.kind for v in check_raw(examples, DRAFT)] == [KIND_TOO_MANY]
    bad = [
        _example(original="초안에 없는 문장입니다"),
        _example(suggestion="가" * 201),
        _example(suggestion="정확도 99%를 달성했습니다"),
    ]
    kinds = [v.kind for v in check_raw(bad, DRAFT)]
    assert kinds == [KIND_ORIGINAL_MISSING, KIND_SUGGESTION_LONG, KIND_INVENTED_NUMBER]


def test_quote_checks_cover_strengths_reasons_and_how_to_fix() -> None:
    review = _review(
        strengths=['"정확도 87%를 달성했습니다"가 좋습니다', '"초안에 없는 문장을 인용합니다"'],
        improvements=[
            Improvement(
                problem="약함",
                how_to_fix=f'"{"가" * 210}"로 바꾸고 "탐지 시간을 99% 줄였습니다"로 쓰세요',
            ),
            Improvement(problem="약함", how_to_fix='"회사 사업과 연결한 문장 예시"를 넣으세요'),
        ],
    )
    violations, wording = check_final(review, DRAFT)
    assert [v.kind for v in violations] == [
        KIND_QUOTE_MISSING,
        KIND_WORDING_LONG,
        KIND_INVENTED_NUMBER,
    ]
    assert wording == 3  # 초안에 없는 how_to_fix 인용은 위반과 별개로 센다


# ── 실행·집계 ──
def test_load_input_builds_minimal_brief_from_frozen_file() -> None:
    inp = load_input(PILOT, "posting_a")
    assert inp.brief.posting.company_name == "삼성전자"
    assert [i.question_id for i in inp.interpretations] == ["q1", "q2"]
    assert inp.brief.risks and inp.brief.company.available


def test_run_one_records_raw_examples_and_violations() -> None:
    spec = DraftSpec(id="g1", file="drafts/g1.txt", posting="posting_a", question_id="q1", flaws=[])
    draft = read_draft(PILOT, spec)
    examples = [
        {"original": "초안에 없는 문장이라 제거됩니다", "suggestion": "x", "reason": "r"},
        {
            "original": "수율 개선에 기여하는 데이터 분석가",
            "suggestion": "수율을 높이는 분석가",
            "reason": "r",
        },
    ]
    outcome = run_one(
        FakeLLMClient([_response(examples)]), spec, draft, load_input(PILOT, "posting_a")
    )
    assert outcome.error is None and outcome.review is not None
    assert len(outcome.raw_examples) == 2 and len(outcome.review.rewrite_examples) == 1
    assert [v.kind for v in outcome.raw_violations] == [KIND_ORIGINAL_MISSING]
    assert outcome.final_violations == []  # 코드 필터가 걸러서 최종은 깨끗하다
    assert outcome.review.char_count.limit == 700


def test_run_one_records_retry_reason_and_summarize_reports_it() -> None:
    spec = DraftSpec(id="g1", file="drafts/g1.txt", posting="posting_a", question_id="q1", flaws=[])
    draft = read_draft(PILOT, spec)
    no_severity = json.loads(_response())
    no_severity["improvements"] = [{"problem": "문제", "how_to_fix": "고치세요"}]
    llm = FakeLLMClient([json.dumps(no_severity, ensure_ascii=False), _response()])
    outcome = run_one(llm, spec, draft, load_input(PILOT, "posting_a"))
    assert outcome.error is None and outcome.review is not None
    assert len(outcome.retry_events) == 1
    event = outcome.retry_events[0]
    assert event["schema"] == "_Response" and "severity" in event["error"]
    assert event["error_type"] == "ValidationError" and event["response_chars"] > 0
    # 다음 초안에는 앞 초안의 재시도가 섞이지 않는다
    again = run_one(FakeLLMClient([_response()]), spec, draft, load_input(PILOT, "posting_a"))
    assert again.retry_events == []
    result = summarize([outcome, again], [spec])
    assert (result.metrics["retried_drafts"], result.metrics["retry_events"]) == (1, 1)
    assert any(f.get("stage") == "retry" and f["draft"] == "g1" for f in result.failures)


def test_run_one_records_failure() -> None:
    spec = DraftSpec(id="g1", file="drafts/g1.txt", posting="posting_a", question_id="q9", flaws=[])
    outcome = run_one(FakeLLMClient([]), spec, "초안", load_input(PILOT, "posting_a"))
    assert outcome.review is None and outcome.error


def test_summarize_counts_over_limit_detection_and_violations() -> None:
    specs = [
        DraftSpec(id="a", file="a", posting="p", question_id="q1", flaws=["over_limit"]),
        DraftSpec(id="b", file="b", posting="p", question_id="q1", flaws=[]),
        DraftSpec(id="c", file="c", posting="p", question_id="q1", flaws=["over_limit"]),
    ]
    over = CharCount(with_spaces=800, without_spaces=700, limit=700, over_limit=True, over_by=100)
    outcomes = [
        ReviewOutcome(draft_id="a", review=_review(char_count=over), usage={"calls": 1}),
        ReviewOutcome(draft_id="b", review=_review(char_count=over), usage={"calls": 1}),
        ReviewOutcome(draft_id="c", error="boom"),
    ]
    metrics = summarize(outcomes, specs).metrics
    assert (metrics["ok"], metrics["errors"]) == (2, 1)
    assert (metrics["over_limit_detected"], metrics["over_limit_expected"]) == (1, 1)
    assert (metrics["over_limit_false_alarms"], metrics["over_limit_clean_drafts"]) == (1, 1)
    assert metrics["final_violations"] == 0


def test_ensure_interpretations_generates_once_and_saves(tmp_path: Path) -> None:
    pilot = tmp_path / "pilot"
    shutil.copytree(PILOT / "inputs", pilot / "inputs")
    copy = pilot / "inputs" / "posting_c_hyundai.json"
    data = json.loads(copy.read_text(encoding="utf-8"))
    copy.write_text(json.dumps({**data, "interpretations": []}, ensure_ascii=False), "utf-8")
    inp = load_input(pilot, "posting_c_hyundai")
    assert inp.interpretations == []
    interp = {
        "question_id": "q1",
        "intent": "의도",
        "evaluated_competencies": [],
        "what_good_answers_show": [],
        "pitfalls": [],
        "company_hooks": [],
    }
    payload = {"interpretations": [interp, {**interp, "question_id": "q2"}]}
    llm = FakeLLMClient([json.dumps(payload, ensure_ascii=False)])
    filled = ensure_interpretations(pilot, inp, llm)
    assert [i.question_id for i in filled.interpretations] == ["q1", "q2"]
    again = ensure_interpretations(pilot, load_input(pilot, "posting_c_hyundai"), FakeLLMClient([]))
    assert len(again.interpretations) == 2  # 저장돼 있어 호출하지 않는다


def test_pilot_inputs_cover_every_draft_question() -> None:
    specs = load_specs(load_key(PILOT))
    for key in {s.posting for s in specs}:
        ids = {q.id for q in load_input(PILOT, key).brief.posting.essay_questions}
        assert {s.question_id for s in specs if s.posting == key} <= ids


# ── 사람 채점 시트 ──
def test_list_findings_ids_and_format() -> None:
    review = _review(rewrite_examples=[_example()], missing_info=["수치가 있나요?"])
    ids = [fid for fid, _ in list_findings(review)]
    assert ids == ["S1", "I1", "E1", "Q1", "R1", "R2", "R3", "R4", "R5"]
    text = format_review(review)
    assert "[I1]" in text and "초안 점수(1~5)" in text


def test_sample_for_sheet_one_per_stratum_and_stable() -> None:
    flaws = {"g1": [], "g2": [], "f1": ["a"], "f2": ["b"], "m1": ["a", "b"], "m2": ["a", "c"]}
    picks = sample_for_sheet(flaws)
    assert sorted(len(flaws[p]) for p in picks) == [0, 1, 2]
    assert picks == sample_for_sheet(flaws)


def test_write_sheet_is_blind_and_never_overwrites(tmp_path: Path) -> None:
    path = tmp_path / "sheet.csv"
    rows = [("item-01", "문항", 700, DRAFT, _review(rewrite_examples=[_example()]))]
    assert write_sheet(path, rows) is True
    with path.open(newline="", encoding="utf-8-sig") as fh:
        got = list(csv.DictReader(fh))
    assert list(got[0]) == COLUMNS
    assert got[0]["item_id"] == "item-01" and got[0]["human_diagnosis"] == ""
    assert "judge" not in " ".join(COLUMNS) and "flaw" not in " ".join(COLUMNS)
    path.write_text("사람이 채운 내용", encoding="utf-8")
    assert write_sheet(path, rows) is False
    assert path.read_text(encoding="utf-8") == "사람이 채운 내용"


@pytest.mark.parametrize("draft_id", ["g1", "f5", "m2"])
def test_pilot_drafts_pass_char_limit_through_review_path(draft_id: str) -> None:
    """실제 초안으로 review_essay의 글자 수 판정이 정답표의 over_limit과 일치한다."""
    specs = {s.id: s for s in load_specs(load_key(PILOT))}
    spec = specs[draft_id]
    inp = load_input(PILOT, spec.posting)
    if not inp.interpretations:  # 현대차 해석은 첫 실행 때 생성되므로 테스트에서는 가짜를 쓴다
        fake = QuestionInterpretation(question_id=spec.question_id, intent="의도")
        inp = inp.model_copy(update={"interpretations": [fake]})
    outcome = run_one(FakeLLMClient([_response()]), spec, read_draft(PILOT, spec), inp)
    assert outcome.review is not None
    assert outcome.review.char_count.over_limit == ("over_limit" in spec.flaws)


# ── 재집계(원래 결과 파일은 수정하지 않는다) ──
def test_quote_stats_separates_verbatim_misquoted_and_suggested_wording() -> None:
    from jobbrief.eval.review_rules import quote_stats

    review = _review(
        strengths=['"정확도 87%를 달성했습니다"가 좋고 "정확도를 높게 달성했다는 요약문"은 아니다'],
        improvements=[
            Improvement(problem="약함", how_to_fix='"회사 사업과 연결한 새 문장 예시"로 바꾸세요'),
            Improvement(problem="약함", how_to_fix='"탐지 시간을 40% 단축했습니다"를 앞에 두세요'),
        ],
    )
    stats = quote_stats(review, DRAFT)
    assert (stats.total, stats.verbatim, stats.misquoted, stats.suggested_wording) == (4, 2, 1, 1)
    violations, wording = check_final(review, DRAFT)
    assert sum(v.kind == KIND_QUOTE_MISSING for v in violations) == stats.misquoted
    assert wording == stats.suggested_wording


def test_recount_uses_preregistered_kinds_and_does_not_touch_source(tmp_path: Path) -> None:
    from jobbrief.eval.review_recount import recount

    spec = load_specs(load_key(PILOT))[0]
    draft = read_draft(PILOT, spec)
    review = _review(strengths=['"초안에 없는 문장을 요약해 인용합니다"'])
    final = [
        Violation(kind=KIND_QUOTE_MISSING, field="strengths[1]", detail="x"),
        Violation(kind=KIND_INVENTED_NUMBER, field="rewrite_examples[1]", detail="[99]"),
    ]
    outcome = ReviewOutcome(draft_id=spec.id, review=review, final_violations=final)
    src = tmp_path / "outputs.json"
    src.write_text(json.dumps({"outcomes": [outcome.model_dump()]}, ensure_ascii=False), "utf-8")
    before = src.read_text("utf-8")
    result = recount(json.loads(before), PILOT, source=src.name)
    assert result.suite == "review_recount"
    assert result.metrics["plagiarism_violations_final"] == 1  # 숫자 지어내기만 위반으로 센다
    assert result.metrics["quotes_misquoted"] == 1 and result.metrics["quote_accuracy"] == 0.0
    assert result.metrics["matches_stored"] is True
    assert src.read_text("utf-8") == before
    assert draft  # 초안 파일을 읽어 판정했다


def test_violation_kind_constants_separate_preregistered_from_extra() -> None:
    from jobbrief.eval.review_rules import EXTRA_KINDS, PLAGIARISM_KINDS, PREREGISTERED_KINDS

    assert PREREGISTERED_KINDS == {KIND_TOO_MANY, KIND_ORIGINAL_MISSING, KIND_SUGGESTION_LONG}
    assert EXTRA_KINDS == {KIND_INVENTED_NUMBER}
    assert PLAGIARISM_KINDS == PREREGISTERED_KINDS | EXTRA_KINDS
    assert not PREREGISTERED_KINDS & EXTRA_KINDS
    assert not {KIND_QUOTE_MISSING, KIND_WORDING_LONG} & PLAGIARISM_KINDS


def test_recount_sums_preregistered_and_extra_kinds(tmp_path: Path) -> None:
    from jobbrief.eval.review_recount import recount

    spec = load_specs(load_key(PILOT))[0]
    final = [
        Violation(kind=KIND_TOO_MANY, field="rewrite_examples", detail="4개"),
        Violation(kind=KIND_INVENTED_NUMBER, field="rewrite_examples[1]", detail="[99]"),
    ]
    outcome = ReviewOutcome(draft_id=spec.id, review=_review(), final_violations=final)
    result = recount({"outcomes": [outcome.model_dump()]}, PILOT, source="x.json")
    assert result.metrics["plagiarism_violations_final"] == 2  # 사전 등록 1 + 추가 검사 1
    assert result.config["preregistered_kinds"] == sorted(
        {KIND_TOO_MANY, KIND_ORIGINAL_MISSING, KIND_SUGGESTION_LONG}
    )
    assert result.config["extra_kinds"] == [KIND_INVENTED_NUMBER]


def test_recount_of_saved_outputs_matches_saved_recount_result() -> None:
    """상수 분리 전후로 저장된 첨삭 출력의 재집계 값이 같다(저장된 결과 파일과 비교, 수정 안 함)."""
    from jobbrief.eval.review_recount import recount

    results = get_settings().data_dir / "eval" / "results"
    outputs_file = results / "2026-12-15_review_run_outputs.json"
    saved_file = results / "2026-12-15_review_recount.json"
    saved = json.loads(saved_file.read_text("utf-8"))
    before = (outputs_file.read_bytes(), saved_file.read_bytes())
    result = recount(json.loads(outputs_file.read_text("utf-8")), PILOT, source=outputs_file.name)
    assert result.metrics == saved["metrics"]
    assert result.breakdown == saved["breakdown"]
    assert (outputs_file.read_bytes(), saved_file.read_bytes()) == before
