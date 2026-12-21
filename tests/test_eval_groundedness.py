"""E4 근거성 평가: 추적 함수, judge 호출, 항목 판정, 집계, 사람 점검 시트(외부 호출 없음)."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from jobbrief.analysis.risk import analyze_risks, analyze_risks_traced
from jobbrief.config import Settings
from jobbrief.eval.groundedness import (
    ClaimJudgement,
    ItemRecord,
    item_verdict,
    judge_item,
    run_groundedness_suite,
)
from jobbrief.eval.groundedness_review import (
    BLIND_COLUMNS,
    CHUNK_CHARS,
    blind_path_for,
    evaluate_review,
    original_path_for,
    rebuild_chunk_texts,
    sample_for_review,
    write_blind_sheet,
    write_review_sheet,
)
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.brief import RiskItem
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.report import RetrievedChunk

CORP = ("삼성전자", "00126380")


def _chunk(cid: str, text: str = "본문") -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=cid,
        text=text,
        corp_code=CORP[1],
        corp_name=CORP[0],
        rcept_no="20260310002820",
        rcept_dt="20260310",
        bsns_year=2025,
        section_path="II. 사업의 내용 > 7. 기타 참고사항",
        score=0.8,
    )


class FakeRetriever:
    def __init__(self, risks: list[RetrievedChunk], direction: list[RetrievedChunk]) -> None:
        self._risks, self._direction = risks, direction

    def retrieve_risks(self, corp_code: str) -> list[RetrievedChunk]:
        return self._risks

    def retrieve_direction(self, corp_code: str) -> list[RetrievedChunk]:
        return self._direction


def _raw(title: str, ids: list[str], desc: str = "설명") -> dict:
    return {"title": title, "description": desc, "chunk_ids": ids}


def _risk_json(risks: list[dict], direction: list[dict]) -> str:
    return json.dumps({"risks": risks, "business_direction": direction}, ensure_ascii=False)


def _claims_json(*verdicts: str, evidence: str | None = "r:1:0") -> str:
    claims = [
        {"claim": f"주장{i}", "verdict": v, "evidence_chunk_id": evidence, "note": None}
        for i, v in enumerate(verdicts)
    ]
    return json.dumps({"claims": claims})


def _claim(verdict: str) -> ClaimJudgement:
    return ClaimJudgement(claim="c", verdict=verdict)  # type: ignore[arg-type]


# --- 항목 판정 규칙 -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("verdicts", "expected"),
    [
        (["supported"], "supported"),
        (["supported", "supported"], "supported"),
        (["supported", "partial"], "partially_supported"),
        (["supported", "unsupported"], "partially_supported"),
        (["partial", "supported"], "partially_supported"),
        (["unsupported", "supported"], "unsupported"),  # 제목 주장이 근거 없음
        (["partial", "partial"], "unsupported"),  # supported가 하나도 없음
        (["unsupported"], "unsupported"),
    ],
)
def test_item_verdict_rules(verdicts: list[str], expected: str) -> None:
    assert item_verdict([_claim(v) for v in verdicts]) == expected


# --- risk.py 추적 ---------------------------------------------------------------------


def test_traced_counts_dropped_items_and_keeps_pool() -> None:
    retriever = FakeRetriever([_chunk("r:1:0"), _chunk("r:1:1")], [_chunk("r:2:0")])
    raw = _risk_json(
        [
            _raw("정상", ["r:1:0"]),
            _raw("id 없음", []),
            _raw("모르는 id", ["bogus"]),
            _raw("", ["r:1:1"]),
        ],
        [_raw("신사업", ["r:2:0"])],
    )
    trace = analyze_risks_traced(
        CORP[1], CORP[0], None, llm=FakeLLMClient([raw]), retriever=retriever
    )
    assert [r.title for r in trace.analysis.risks] == ["정상"]
    assert set(trace.pool) == {"r:1:0", "r:1:1", "r:2:0"}
    assert trace.stats.raw_items == 5
    assert trace.stats.dropped_no_chunk_ids == 1
    assert trace.stats.dropped_unknown_ids == 1
    assert trace.stats.dropped_empty_text == 1
    assert trace.stats.dropped == 3


def test_analyze_risks_unchanged_by_trace() -> None:
    retriever = FakeRetriever([_chunk("r:1:0")], [])
    raw = _risk_json([_raw("환율", ["r:1:0"])], [])
    plain = analyze_risks(CORP[1], CORP[0], None, llm=FakeLLMClient([raw]), retriever=retriever)
    traced = analyze_risks_traced(
        CORP[1], CORP[0], None, llm=FakeLLMClient([raw]), retriever=retriever
    )
    assert plain == traced.analysis


def test_traced_unavailable_without_llm_call() -> None:
    llm = FakeLLMClient([])
    trace = analyze_risks_traced(CORP[1], CORP[0], None, llm=llm, retriever=FakeRetriever([], []))
    assert trace.analysis.available is False and trace.stats.raw_items == 0
    assert llm.calls == []


# --- judge 호출 -----------------------------------------------------------------------


def _item(ids: list[str]) -> RiskItem:
    cites = [
        Citation(source_type="business_report", title="t", ref=i, snippet="앞부분") for i in ids
    ]
    return RiskItem(title="제목", description="설명", citations=cites)


def test_judge_sees_full_chunk_text_not_snippet() -> None:
    long_text = "가" * 300 + "뒤쪽에만 있는 근거"
    pool = {"r:1:0": _chunk("r:1:0", long_text)}
    llm = FakeLLMClient([_claims_json("supported")])
    claims, invalid = judge_item(llm, "삼성전자", 2025, "risk", _item(["r:1:0"]), pool)
    assert "뒤쪽에만 있는 근거" in llm.calls[0][1]
    assert claims[0].verdict == "supported" and invalid == 0


def test_supported_with_evidence_outside_citations_is_counted() -> None:
    pool = {"r:1:0": _chunk("r:1:0")}
    llm = FakeLLMClient([_claims_json("supported", "supported", evidence="없는-id")])
    _, invalid = judge_item(llm, "삼성전자", 2025, "risk", _item(["r:1:0"]), pool)
    assert invalid == 2


# --- suite ----------------------------------------------------------------------------


def _suite(responses: list[str], tmp_path: Path, retriever: FakeRetriever | None = None):
    retriever = retriever or FakeRetriever([_chunk("r:1:0"), _chunk("r:1:1")], [_chunk("r:2:0")])
    return run_groundedness_suite(
        FakeLLMClient(responses),
        retriever,
        corps=(CORP,),
        settings=Settings(llm_model="test-model"),
        children_dir=tmp_path / "children",
    )


def test_judge_llm_is_separate_from_generator(tmp_path: Path) -> None:
    """생성과 채점에 다른 클라이언트를 쓸 수 있다(effort 실험에서 judge를 고정하기 위해)."""
    generator = FakeLLMClient([_risk_json([_raw("A", ["r:1:0"])], [])])
    judge = FakeLLMClient([_claims_json("supported")])
    retriever = FakeRetriever([_chunk("r:1:0")], [])
    result, records, _ = run_groundedness_suite(
        generator,
        retriever,
        judge_llm=judge,
        corps=(CORP,),
        settings=Settings(llm_model="test-model"),
        children_dir=tmp_path / "children",
    )
    assert len(generator.calls) == 1 and len(judge.calls) == 1
    assert records[0].verdict == "supported" and result.metrics["items_judged"] == 1


def test_suite_metrics_and_intermediate_files(tmp_path: Path) -> None:
    raw = _risk_json(
        [_raw("A", ["r:1:0"]), _raw("B", ["r:1:1"]), _raw("무인용", [])],
        [_raw("C", ["r:2:0"])],
    )
    responses = [
        raw,
        _claims_json("supported"),  # A
        _claims_json("supported", "partial"),  # B -> partially_supported
        _claims_json("unsupported"),  # C -> unsupported
    ]
    result, records, texts = _suite(responses, tmp_path)
    m = result.metrics
    assert (m["items_judged"], m["items_supported"]) == (3, 1)
    assert m["items_partially_supported"] == 1 and m["items_unsupported"] == 1
    assert m["citation_accuracy"] == pytest.approx(2 / 3)
    assert m["strict_citation_accuracy"] == pytest.approx(1 / 3)
    assert m["passed"] is False and m["strict_passed"] is False
    assert m["missing_citation_items"] == 1 and m["missing_citation_passed"] is False
    assert m["final_items_without_citation"] == 0
    assert result.config["judge_model"] == "test-model"
    assert {f["item_id"] for f in result.failures} == {records[1].item_id, records[2].item_id}
    assert texts[records[0].item_id][0].startswith("[r:1:0]")
    assert (tmp_path / "children" / f"groundedness_risks_{CORP[1]}.json").exists()
    assert (tmp_path / "children" / f"groundedness_judged_{CORP[1]}.json").exists()


def test_suite_all_supported_passes_and_no_missing(tmp_path: Path) -> None:
    raw = _risk_json([_raw("A", ["r:1:0"])], [])
    result, _, _ = _suite([raw, _claims_json("supported")], tmp_path)
    assert result.metrics["passed"] is True and result.metrics["strict_passed"] is True
    assert result.metrics["missing_citation_passed"] is True
    assert result.failures == []


def test_judge_failure_is_counted_not_hidden(tmp_path: Path) -> None:
    raw = _risk_json([_raw("A", ["r:1:0"]), _raw("B", ["r:1:1"])], [])
    # A: judge 응답이 두 번 모두 JSON이 아니면 재시도 후 실패한다. B: 정상.
    responses = [raw, "not json", "still not json", _claims_json("supported")]
    result, records, _ = _suite(responses, tmp_path)
    assert result.metrics["judge_errors"] == 1
    assert result.metrics["items_judged"] == 1
    assert records[0].verdict is None and records[0].error
    assert any(f["verdict"] == "judge_error" for f in result.failures)


def test_suite_raises_when_nothing_indexed(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="색인"):
        _suite([], tmp_path, retriever=FakeRetriever([], []))


# --- 사람 점검 ------------------------------------------------------------------------


def _rec(i: int, verdict: str) -> ItemRecord:
    return ItemRecord(
        item_id=f"c:risk:{i:02d}",
        corp_name="가",
        kind="risk",
        title=f"제목{i}",
        description="설명",
        chunk_ids=["x"],
        claims=[ClaimJudgement(claim="주장", verdict="supported", note=None)],
        verdict=verdict,  # type: ignore[arg-type]
    )


def _records() -> list[ItemRecord]:
    return [_rec(i, "supported") for i in range(30)] + [
        _rec(100 + i, "unsupported" if i % 2 else "partially_supported") for i in range(12)
    ]


def test_sample_is_deterministic_and_stratified() -> None:
    first = sample_for_review(_records())
    second = sample_for_review(list(reversed(_records())))
    assert [r.item_id for r in first] == [r.item_id for r in second]
    assert len(first) == 15
    assert sum(r.verdict != "supported" for r in first) == 8  # non-supported 상한
    assert sum(r.verdict == "supported" for r in first) == 7


def test_sample_takes_all_when_few() -> None:
    few = [_rec(1, "supported"), _rec(2, "unsupported")]
    assert len(sample_for_review(few)) == 2


def test_sheet_not_overwritten_and_judge_columns_last(tmp_path: Path) -> None:
    sheet = tmp_path / "s.csv"
    sample = sample_for_review(_records())
    assert write_review_sheet(sheet, sample, {sample[0].item_id: ["[x] (섹션) 본문"]}) is True
    with sheet.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert list(rows[0])[-2:] == ["judge_verdict", "judge_claims"]
    assert rows[0]["human_verdict"] == ""
    sheet.write_text("사람이 입력한 내용", encoding="utf-8")
    assert write_review_sheet(sheet, sample, {}) is False
    assert sheet.read_text(encoding="utf-8") == "사람이 입력한 내용"


def _fill(sheet: Path, human: dict[int, str]) -> None:
    with sheet.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for idx, verdict in human.items():
        rows[idx]["human_verdict"] = verdict
    with sheet.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def test_agreement_and_false_support(tmp_path: Path) -> None:
    sheet = tmp_path / "s.csv"
    sample = sample_for_review(_records())
    write_review_sheet(sheet, sample, {})
    judge = [r.verdict for r in sample]
    # 앞 4개만 채운다: 3개는 judge와 같게, 하나는 judge supported인데 사람은 unsupported.
    idx_sup = judge.index("supported")
    human = {
        idx_sup: "unsupported",
        **{
            i: ("partial" if judge[i] == "partially_supported" else judge[i])
            for i in range(3)
            if i != idx_sup
        },
    }
    _fill(sheet, human)
    result = evaluate_review(sheet)
    m = result.metrics
    assert m["reviewed_items"] == len(human) and m["sheet_rows"] == 15
    assert m["judge_human_agreement"] == pytest.approx((len(human) - 1) / len(human))
    judge_sup_reviewed = sum(judge[i] == "supported" for i in human)
    assert m["judge_supported_reviewed"] == judge_sup_reviewed
    # 사람이 unsupported로 본 judge-supported 항목은 정확히 하나다.
    assert m["judge_false_support_rate"] == pytest.approx(1 / judge_sup_reviewed)
    assert len(result.failures) == 1


def test_review_rejects_unknown_verdict(tmp_path: Path) -> None:
    sheet = tmp_path / "s.csv"
    write_review_sheet(sheet, sample_for_review(_records()), {})
    _fill(sheet, {0: "맞음"})
    with pytest.raises(ValueError, match="human_verdict"):
        evaluate_review(sheet)


def test_review_empty_sheet_has_no_rate(tmp_path: Path) -> None:
    sheet = tmp_path / "s.csv"
    write_review_sheet(sheet, sample_for_review(_records()), {})
    m = evaluate_review(sheet).metrics
    assert m["reviewed_items"] == 0 and m["judge_human_agreement"] is None


# --- blind 시트 -----------------------------------------------------------------------


def _blind_pair(
    tmp_path: Path, long_text: str = "가" * 3000
) -> tuple[Path, Path, list[ItemRecord]]:
    sample = sample_for_review(_records())
    texts = {r.item_id: [f"[x] (섹션) {long_text}"] for r in sample}
    original = tmp_path / "groundedness_review_2026-12-15.csv"
    write_review_sheet(original, sample, texts)
    blind = blind_path_for(original)
    assert write_blind_sheet(blind, sample, texts) is True
    return original, blind, sample


def _rewrite(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def test_blind_sheet_has_no_judge_and_keeps_full_chunks(tmp_path: Path) -> None:
    original, blind, _ = _blind_pair(tmp_path)
    with blind.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)
    assert reader.fieldnames == BLIND_COLUMNS and "judge" not in blind.read_text("utf-8-sig")
    with original.open(encoding="utf-8-sig", newline="") as fh:
        orig_rows = list(csv.DictReader(fh))
    assert len(rows[0]["cited_chunks"]) > CHUNK_CHARS >= len(orig_rows[0]["cited_chunks"])
    assert write_blind_sheet(blind, [], {}) is False  # 덮어쓰지 않음


def test_review_accepts_blind_sheet_and_merges_by_item_id(tmp_path: Path) -> None:
    original, blind, sample = _blind_pair(tmp_path)
    _fill(blind, {0: "supported", 1: "unsupported"})
    m = evaluate_review(blind).metrics
    assert m["reviewed_items"] == 2
    expected = sum(
        h == r.verdict for h, r in zip(["supported", "unsupported"], sample[:2], strict=True)
    )
    assert m["judge_human_agreement"] == pytest.approx(expected / 2)


def test_non_independent_rows_are_split_out(tmp_path: Path) -> None:
    _, blind, sample = _blind_pair(tmp_path)
    with blind.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for r, s in zip(rows[:4], sample[:4], strict=True):
        r["human_verdict"] = s.verdict  # judge와 일치
    rows[0]["human_verdict"] = "unsupported" if sample[0].verdict != "unsupported" else "supported"
    rows[1]["human_note"] = "judge 메모를 본 뒤 판정함(비독립)"
    _rewrite(blind, rows)
    res = evaluate_review(blind)
    m = res.metrics
    assert m["reviewed_items"] == 4 and m["independent_reviewed_items"] == 3
    assert m["judge_human_agreement"] == pytest.approx(3 / 4)
    assert m["independent_judge_human_agreement"] == pytest.approx(2 / 3)
    assert sample[1].item_id in res.notes[-1]


def test_blind_row_order_does_not_matter(tmp_path: Path) -> None:
    _, blind, sample = _blind_pair(tmp_path)
    _fill(blind, {0: sample[0].verdict})  # type: ignore[dict-item]
    with blind.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    _rewrite(blind, list(reversed(rows)))
    assert evaluate_review(blind).metrics["judge_human_agreement"] == 1.0


def test_blind_id_mismatch_raises(tmp_path: Path) -> None:
    _, blind, _ = _blind_pair(tmp_path)
    with blind.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    missing = rows[1:]  # 원본에는 있고 blind에는 없는 id
    _rewrite(blind, missing)
    with pytest.raises(ValueError, match="원본에만 있음"):
        evaluate_review(blind)
    extra = [*rows, {**rows[0], "item_id": "zz:risk:99"}]  # blind에만 있는 id
    _rewrite(blind, extra)
    with pytest.raises(ValueError, match="blind에만 있음"):
        evaluate_review(blind)
    _rewrite(blind, [*rows, rows[0]])  # 중복
    with pytest.raises(ValueError, match="blind 중복"):
        evaluate_review(blind)


def test_blind_without_original_raises(tmp_path: Path) -> None:
    original, blind, _ = _blind_pair(tmp_path)
    original.unlink()
    with pytest.raises(ValueError, match="원본 시트가 없습니다"):
        evaluate_review(blind)
    with pytest.raises(ValueError, match="_blind"):
        original_path_for(tmp_path / "other.csv")


def test_rebuild_chunk_texts_full_text_and_missing_id() -> None:
    retriever = FakeRetriever([_chunk("x", "나" * 3000)], [_chunk("y", "방향")])
    ok = _rec(1, "supported")
    texts = rebuild_chunk_texts([ok], retriever)
    assert texts[ok.item_id][0].endswith("나" * 3000)
    bad = ok.model_copy(update={"chunk_ids": ["nope"]})
    with pytest.raises(ValueError, match="nope"):
        rebuild_chunk_texts([bad], retriever)
