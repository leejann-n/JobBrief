"""Phase 18 근거 검증 노드·평가 도구 테스트(외부 호출 없음, 가짜 LLM)."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest

from jobbrief.analysis.verify import (
    MIN_DESCRIPTION_CHARS,
    _Span,
    delete_spans,
    is_deletion_of,
    item_refs,
    verify_items,
)
from jobbrief.eval.budget import CostGuard
from jobbrief.eval.critical_path import new_structure_seconds
from jobbrief.eval.groundedness import ClaimJudgement
from jobbrief.eval.judge_client import make_judge_client
from jobbrief.eval.risk_verify import judge_arms, missing_tokens
from jobbrief.eval_analysis import phase18 as p18
from jobbrief.eval_analysis.phase18_sheet import write_sheets
from jobbrief.llm.client import AnthropicClient
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.brief import RiskAnalysis, RiskItem
from jobbrief.schemas.report import RetrievedChunk

ROOT = Path(__file__).resolve().parents[1]
LONG = "회사는 환율 변동으로 매출이 줄 수 있다고 밝혔다. 또한 업계 전반의 수요가 둔화될 것이다."


def _chunk(cid: str, text: str = "환율 변동이 매출에 영향을 줄 수 있다.") -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=cid,
        text=text,
        corp_code="00000001",
        corp_name="가상전자",
        rcept_no="2026",
        rcept_dt="20260310",
        bsns_year=2025,
        section_path="II. 사업의 내용",
        score=0.9,
    )


def _item(title: str, desc: str, cid: str = "c1") -> RiskItem:
    return RiskItem(
        title=title,
        description=desc,
        category="business",
        citations=[_chunk(cid).to_citation()],
    )


class Lookup:
    def chunks_by_id(self, ids):
        return {i: _chunk(i) for i in ids}


def _llm(items: list[dict]) -> FakeLLMClient:
    return FakeLLMClient([json.dumps({"items": items})])


def _v(ref: str, verdict: str, spans: list[str] | None = None, field: str = "description") -> dict:
    return {
        "ref": ref,
        "verdict": verdict,
        "delete_spans": [{"field": field, "text": s, "problem": "addition"} for s in spans or []],
        "reason": None if verdict == "keep" else "사유",
    }


# ── 삭제 적용 ──────────────────────────────────────────────────────────────
def test_delete_spans_removes_only_exact_text_and_counts_invalid() -> None:
    spans = [
        _Span(text="또한 업계 전반의 수요가 둔화될 것이다."),
        _Span(text="없는 문장"),
        _Span(text="  "),
    ]
    out, removed, invalid = delete_spans(LONG, spans)
    assert out == "회사는 환율 변동으로 매출이 줄 수 있다고 밝혔다."
    assert [r.text for r in removed] == ["또한 업계 전반의 수요가 둔화될 것이다."]
    assert invalid == 2
    assert is_deletion_of(LONG, out) and not is_deletion_of(out, LONG)


# ── verify_items ───────────────────────────────────────────────────────────
def test_verify_keep_trim_drop_and_title_span_drop() -> None:
    risks = [
        _item("환율 위험", LONG),
        _item("수요 둔화", LONG),
        _item("잘못된 제목", LONG),
        _item("제목 문제", LONG),
    ]
    direction = [_item("투자 확대", "짧은 설명이다.")]
    llm = _llm(
        [
            _v("r1", "keep"),
            _v("r2", "trim", ["또한 업계 전반의 수요가 둔화될 것이다."]),
            _v("r3", "drop"),
            _v("r4", "trim", ["제목 문제"], field="title"),
            _v("d1", "trim", ["짧은"]),  # 지운 뒤 20자 미만 → 제거
        ]
    )
    res = verify_items("가상전자", 2025, risks, direction, llm=llm, lookup=Lookup())
    assert [r.title for r in res.risks] == ["환율 위험", "수요 둔화"]
    assert res.risks[1].description == "회사는 환율 변동으로 매출이 줄 수 있다고 밝혔다."
    assert res.risks[0].description == LONG
    assert res.business_direction == []
    actions = {v.ref: v.action for v in res.verification.items}
    assert actions == {
        "r1": "keep",
        "r2": "trimmed",
        "r3": "dropped",
        "r4": "dropped",
        "d1": "dropped",
    }
    assert res.verification.ran and len(llm.calls) == 1  # 회사당 1회
    assert MIN_DESCRIPTION_CHARS == 20
    # 인용은 그대로, 지운 구간 기록은 원문 그대로
    assert res.risks[1].citations == risks[1].citations
    assert res.verification.items[1].removed[0].problem == "addition"
    assert res.verification.items[1].description_before == LONG


def test_verify_missing_verdict_and_unknown_ref_and_invalid_trim() -> None:
    risks = [_item("가", LONG), _item("나", LONG)]
    llm = _llm([_v("r1", "trim", ["본문에 없는 구간"]), _v("zz", "drop")])  # r2 응답 없음
    res = verify_items("가상전자", 2025, risks, [], llm=llm, lookup=Lookup())
    assert [r.description for r in res.risks] == [LONG, LONG]  # 유지
    first, second = res.verification.items
    assert first.action == "keep" and first.invalid_spans == 1
    assert second.action == "keep" and second.reason == "검증기가 답하지 않음"


def test_verify_without_items_makes_no_llm_call() -> None:
    llm = FakeLLMClient([])
    res = verify_items("가상전자", 2025, [], [], llm=llm, lookup=Lookup())
    assert llm.calls == [] and not res.verification.ran


def test_item_refs_match_evaluation_numbering() -> None:
    refs = item_refs([_item("a", "x"), _item("b", "y")], [_item("c", "z")])
    assert [r for r, _ in refs] == ["r1", "r2", "d1"]


# ── 그래프 노드 ────────────────────────────────────────────────────────────
def _node_deps(llm: FakeLLMClient, verify: bool):
    from jobbrief.graph.deps import BriefDeps

    return BriefDeps(
        llm=llm,
        experience_store=None,  # type: ignore[arg-type]
        briefs_dir=Path("."),
        retriever=Lookup(),  # type: ignore[arg-type]
        verify_risks=verify,
    )


def _state() -> dict[str, Any]:
    from jobbrief.schemas.posting import PostingAnalysis

    return {
        "posting": PostingAnalysis(
            company_name="가상전자",
            job_title="x",
            responsibilities=[],
            requirements=[],
            essay_questions=[],
        ),
        "risks": [_item("환율", LONG)],
        "business_direction": [],
        "risk_available": True,
        "report_year": 2025,
    }


def test_node_is_off_by_default_and_calls_no_llm() -> None:
    from jobbrief.graph.nodes import build_nodes

    llm = FakeLLMClient([])
    out = build_nodes(_node_deps(llm, verify=False))["verify_risks"](_state())
    assert llm.calls == [] and "risks" not in out and out["timings"]["verify_risks"] >= 0


def test_node_failure_keeps_items_and_records_error() -> None:
    from jobbrief.graph.nodes import build_nodes

    llm = FakeLLMClient(["not json", "still not json"])
    out = build_nodes(_node_deps(llm, verify=True))["verify_risks"](_state())
    assert "risks" not in out  # 검증 전 항목이 state에 그대로 남는다
    assert "verify_risks" in out["errors"]


def test_node_applies_verification() -> None:
    from jobbrief.graph.nodes import build_nodes

    llm = _llm([_v("r1", "trim", ["또한 업계 전반의 수요가 둔화될 것이다."])])
    out = build_nodes(_node_deps(llm, verify=True))["verify_risks"](_state())
    assert out["risks"][0].description.endswith("밝혔다.")
    assert out["risk_verification"].items[0].action == "trimmed"


def test_analysis_schema_roundtrip_with_default_verification() -> None:
    from jobbrief.schemas.brief import RiskVerification

    assert RiskVerification().ran is False
    assert RiskAnalysis().risks == []


# ── 제품 경로는 JUDGE_LLM_MODEL을 읽지 않는다 ───────────────────────────────
def test_product_paths_never_read_judge_model() -> None:
    src = ROOT / "src" / "jobbrief"
    allowed = {src / "config.py", src / "eval" / "judge_client.py"}
    offenders = []
    for path in src.rglob("*.py"):
        if path in allowed or "eval" in path.relative_to(src).parts[:1]:
            continue
        if "eval_analysis" in path.relative_to(src).parts[:1]:
            continue
        text = path.read_text(encoding="utf-8")
        if "judge_llm_model" in text or "JUDGE_LLM_MODEL" in text:
            offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_judge_client_requires_priced_model() -> None:
    from jobbrief.config import Settings

    with pytest.raises(ValueError, match="비어"):
        make_judge_client(Settings(_env_file=None, judge_llm_model=None), client=object())
    with pytest.raises(ValueError, match="단가"):
        make_judge_client(Settings(_env_file=None, judge_llm_model="claude-x"), client=object())
    client = make_judge_client(
        Settings(_env_file=None, judge_llm_model="claude-opus-5-5"), client=object()
    )
    assert client.model == "claude-opus-5-5" and client.price_multiplier == 2.0


def test_request_uses_client_model_and_cost_guard_applies_multiplier() -> None:
    class _Usage:
        input_tokens, output_tokens = 1_000_000, 0

    class _Resp:
        usage = _Usage()
        content: list = []
        stop_reason = "end_turn"

    class _Messages:
        def __init__(self) -> None:
            self.requests: list[dict] = []

        def create(self, **req):
            self.requests.append(req)
            return _Resp()

    class _Api:
        def __init__(self) -> None:
            self.messages = _Messages()

    from jobbrief.config import Settings

    settings = Settings(_env_file=None, llm_model="claude-sonnet-5-5")
    plain = AnthropicClient(settings, client=_Api())
    opus = AnthropicClient(settings, client=_Api(), model="claude-opus-5-5")
    plain.complete("s", "u")
    opus.complete("s", "u")
    assert plain._client.messages.requests[0]["model"] == "claude-sonnet-5-5"
    assert opus._client.messages.requests[0]["model"] == "claude-opus-5-5"
    guard = CostGuard(100.0)
    guard.watch(plain)
    assert guard.spent() == pytest.approx(2.0)
    guard.watch(opus)
    assert guard.spent() == pytest.approx(2.0 + 4.0)


def test_critical_path_includes_verification_after_risks() -> None:
    nodes = {
        "risk_analysis": 40.0,
        "verify_risks": 15.0,
        "company_snapshot": 20.0,
        "gap_analysis": 10.0,
    }
    assert new_structure_seconds(nodes) == 65.0
    del nodes["verify_risks"]
    assert new_structure_seconds(nodes) == 50.0


# ── 평가: judge_arms ───────────────────────────────────────────────────────
def _claims(*verdicts: str) -> str:
    return json.dumps(
        {
            "claims": [
                {"claim": f"c{i}", "verdict": v, "evidence_chunk_id": "c1"}
                for i, v in enumerate(verdicts)
            ]
        }
    )


def test_judge_arms_judges_a_all_and_b_only_when_trimmed() -> None:
    from jobbrief.analysis.risk import DropStats, RiskTrace

    risks = [_item("환율 위험", LONG), _item("수요 둔화", LONG), _item("삭제될 항목", LONG)]
    trace = RiskTrace(
        analysis=RiskAnalysis(risks=risks, available=True, report_year=2025),
        pool={"c1": _chunk("c1")},
        stats=DropStats(),
    )
    verify = verify_items(
        "가상전자",
        2025,
        risks,
        [],
        llm=_llm(
            [
                _v("r1", "keep"),
                _v("r2", "trim", ["또한 업계 전반의 수요가 둔화될 것이다."]),
                _v("r3", "drop"),
            ]
        ),
        lookup=Lookup(),
    )
    # A 판정 3회(supported, partial, unsupported) + B 바뀐 항목 1회(supported)
    judge = FakeLLMClient(
        [_claims("supported"), _claims("supported", "partial"), _claims("unsupported")]
    )
    judge._responses.append(_claims("supported"))  # type: ignore[union-attr]
    items = judge_arms(judge, "가상전자", "00000001", trace, verify)
    assert len(judge.calls) == 4
    keep, trimmed, dropped = items
    assert keep.b is not None and keep.b.verdict == keep.a.verdict == "supported"
    assert trimmed.a.verdict == "partially_supported" and trimmed.b.verdict == "supported"
    assert dropped.action == "dropped" and dropped.b is None and dropped.b_description is None
    assert trimmed.item_id == "00000001:risk:2" and trimmed.ref == "r2"


class _Retriever:
    def retrieve_risks(self, corp_code: str) -> list[RetrievedChunk]:
        return [_chunk("c1")]

    def retrieve_direction(self, corp_code: str) -> list[RetrievedChunk]:
        return []

    chunks_by_id = Lookup().chunks_by_id


def test_run_dev_generates_verifies_and_reuses_generation(tmp_path: Path) -> None:
    from jobbrief.eval.risk_verify import run_dev

    gen = FakeLLMClient(
        [
            json.dumps(
                {
                    "risks": [
                        {
                            "title": "환율",
                            "description": LONG,
                            "category": "business",
                            "chunk_ids": ["c1"],
                        }
                    ],
                    "business_direction": [],
                }
            )
        ]
    )
    ver = _llm([_v("r1", "trim", ["또한 업계 전반의 수요가 둔화될 것이다."])])
    corps = [("개발사", "00000009")]
    out = run_dev(gen, ver, _Retriever(), _Retriever(), corps, tmp_path)
    assert out[0]["items"][0]["action"] == "trimmed" and len(gen.calls) == 1
    assert (tmp_path / "groundedness_risks_00000009.json").exists()
    assert (tmp_path / "dev_verified_00000009.json").exists()
    # 저장된 생성 결과를 다시 쓰면 생성기는 부르지 않는다
    ver2 = _llm([_v("r1", "keep")])
    again = run_dev(gen, ver2, _Retriever(), _Retriever(), corps, tmp_path, reuse_generation=True)
    assert again[0]["items"][0]["action"] == "keep" and len(gen.calls) == 1


def test_dev_command_refuses_e4_companies() -> None:
    import importlib.util
    from argparse import Namespace

    spec = importlib.util.spec_from_file_location("phase18_cli", ROOT / "scripts" / "phase18.py")
    assert spec and spec.loader
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    for corp in (None, ["삼성전자:00126380"]):
        args = Namespace(corp=corp, raw_dir="x", max_cost=1.5, reuse_generation=False)
        with pytest.raises(SystemExit, match="E4 4개사가 아닌"):
            cli.cmd_dev(args)


def test_missing_tokens_flags_numbers_and_latin_words_not_in_chunk() -> None:
    chunk = "매출은 1,234억 원이며 TechInsights가 아닌 자체 조사다."
    assert missing_tokens("매출 1234억 원, techinsights", chunk) == []
    assert missing_tokens("매출 999억 원, Gartner 전망", chunk) == ["999", "Gartner"]


# ── 평가: 사전 등록 규칙 ───────────────────────────────────────────────────
def _paired(
    item_id: str,
    action: str,
    a: str | None,
    b: str | None,
    a_desc: str = "가" * 100,
    b_desc: str | None = None,
) -> dict:
    return {
        "item_id": item_id,
        "ref": "r1",
        "corp_name": "회사",
        "kind": "risk",
        "chunk_ids": ["c1"],
        "action": action,
        "a_title": "제목",
        "a_description": a_desc,
        "b_description": None if action == "dropped" else (b_desc or a_desc),
        "a": {"verdict": a},
        "b": None if action == "dropped" else {"verdict": b},
    }


def _run(n_keep_sup: int, n_improved: int = 0, n_worse: int = 0, n_drop: int = 0) -> list[dict]:
    items = [_paired(f"k{i}", "keep", "supported", "supported") for i in range(n_keep_sup)]
    items += [
        _paired(f"i{i}", "trimmed", "partially_supported", "supported", b_desc="가" * 80)
        for i in range(n_improved)
    ]
    items += [
        _paired(f"w{i}", "trimmed", "supported", "partially_supported", b_desc="가" * 80)
        for i in range(n_worse)
    ]
    items += [_paired(f"d{i}", "dropped", "partially_supported", None) for i in range(n_drop)]
    return items


def test_sign_test_one_sided_exact() -> None:
    assert p18.sign_test_one_sided(0, 0) == 1.0
    assert p18.sign_test_one_sided(5, 0) == pytest.approx(1 / 32)
    assert p18.sign_test_one_sided(4, 1) == pytest.approx(6 / 32)


def test_judge_achieved_when_all_rules_met() -> None:
    runs = [_run(40, n_improved=4) for _ in range(4)]
    human = {(r, f"i{i}"): "supported" for r in range(4) for i in range(4)}
    out = p18.judge(runs, human)
    assert out["label"] == "달성"
    checks = out["checks"]
    assert checks["S1"]["runs_at_target"] == 4
    assert checks["S2"]["improved"] == 16 and checks["S2"]["met"]
    assert checks["G2"]["median_reduction"] == pytest.approx(0.2)
    assert checks["S3"]["human_strict"] == 1.0


def test_judge_target_missed_is_decided_by_s1_only() -> None:
    runs = [_run(30, n_improved=2, n_drop=1) for _ in range(4)]  # B strict = 1.0 이지만 아래로
    runs[0] = _run(30, n_improved=0) + [
        _paired(f"x{i}", "keep", "partially_supported", "partially_supported") for i in range(10)
    ]
    runs[1] = list(runs[0])
    runs[2] = list(runs[0])  # 3회가 0.75 → 4회 중 1회만 목표 이상
    out = p18.judge(runs, None)
    assert out["checks"]["S1"]["runs_at_target"] == 1
    assert out["label"] == "목표 미달"


def test_judge_not_accepted_when_guard_or_human_fails() -> None:
    # S1은 만족하지만 악화 항목이 4개(G3 위반) → 개선 인정 안 함
    runs = [_run(40, n_improved=4, n_worse=1) for _ in range(4)]
    out = p18.judge(runs, {(0, "i0"): "supported"})
    assert out["checks"]["G3"]["worsened"] == 4 and not out["checks"]["G3"]["met"]
    assert out["label"] == "개선 인정 안 함(검증 불충분)"
    # 사람 표본이 judge보다 0.10 넘게 낮으면 S3 실패
    runs = [_run(40, n_improved=4) for _ in range(4)]
    human = {(0, f"i{i}"): "partially_supported" for i in range(4)}
    human.update({(1, f"k{i}"): "supported" for i in range(6)})
    out = p18.judge(runs, human)
    assert out["checks"]["S3"]["met"] is False
    assert out["label"] == "개선 인정 안 함(검증 불충분)"


def test_judge_pending_without_human_sheet() -> None:
    runs = [_run(40, n_improved=4) for _ in range(4)]
    assert p18.judge(runs, None)["label"] == "미정(사람 판정 전)"


def test_drop_guard_blocks_excessive_removal() -> None:
    runs = [_run(30, n_improved=2, n_drop=8) for _ in range(4)]  # 20% 제거
    assert p18.judge(runs, None)["checks"]["G1"]["met"] is False


def test_audit_sample_prefers_changed_items_and_is_deterministic() -> None:
    runs = [_run(20, n_improved=3, n_worse=1), _run(20, n_improved=2)]
    first = p18.select_audit_sample(runs)
    again = p18.select_audit_sample(runs)
    assert first == again and len(first) == 30
    ids = {(r, i) for r, i in first}
    changed = {
        (r, str(x["item_id"]))
        for r, items in enumerate(runs)
        for x in items
        if x["action"] == "trimmed"
    }
    assert changed <= ids  # 바뀐 항목(6개)은 모두 들어간다
    assert len(p18.select_audit_sample(runs, max_items=4)) == 4


def test_read_human_sheet_accepts_codes_and_rejects_unknown(tmp_path: Path) -> None:
    path = tmp_path / "ids.csv"
    path.write_text(
        "sheet_id,run,item_id,human_verdict,human_note\n"
        "s01,0,a:risk:1,1,\ns02,1,a:risk:2,2,\ns03,2,a:risk:3,unsupported,\ns04,3,a:risk:4,,\n",
        encoding="utf-8",
    )
    assert p18.read_human_sheet(path) == {
        (0, "a:risk:1"): "supported",
        (1, "a:risk:2"): "partially_supported",
        (2, "a:risk:3"): "unsupported",
    }
    path.write_text("sheet_id,run,item_id,human_verdict,human_note\ns01,0,x,9,\n", encoding="utf-8")
    with pytest.raises(ValueError, match="알 수 없는"):
        p18.read_human_sheet(path)


def test_sheet_hides_arm_and_judge_information(tmp_path: Path) -> None:
    runs = [_run(3, n_improved=2)]
    for item in runs[0]:
        item["a"]["claims"] = [ClaimJudgement(claim="비밀 판정", verdict="supported").model_dump()]
    selected = p18.select_audit_sample(runs)
    paths = write_sheets(
        selected,
        runs,
        {"c1": _chunk("c1")},
        raw_dir=tmp_path / "raw",
        ids_path=tmp_path / "ids.csv",
    )
    text = paths["judging"].read_text(encoding="utf-8-sig")
    with paths["judging"].open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == ["번호", "판정할 문장", "관련 청크 부분", "판정(1·2·3)", "메모"]
        rows = list(reader)
    assert len(rows) == len(selected) == 5
    for banned in ("trimmed", "keep", "dropped", "supported", "비밀 판정", "action"):
        assert banned not in text
    assert "환율 변동이 매출에 영향을 줄 수 있다." in rows[0]["관련 청크 부분"]
    ids = paths["ids"].read_text(encoding="utf-8-sig")
    assert "환율" not in ids and "human_verdict" in ids  # 커밋용은 ID만
    assert (tmp_path / "raw" / "selection_record.json").exists()


def test_prompt_is_separate_from_judge_prompt() -> None:
    verifier = (ROOT / "prompts/analysis/risk_verifier.md").read_text(encoding="utf-8")
    judge = (ROOT / "prompts/shared/judge_groundedness.md").read_text(encoding="utf-8")

    def lines(text: str) -> set[str]:
        # 자리표시자 머리말(회사: …)은 형식이라 제외한다
        return {s for s in (x.strip() for x in text.splitlines()) if len(s) > 25 and "{{" not in s}

    assert lines(verifier) & lines(judge) == set()  # 같은 문장을 쓰지 않는다(J-2 1번)
