"""Phase 14 4-0: 비용 상한, 청크 ID 조회, E4 judge만 재채점, 실행 조건 기록, 뒤집힌 항목 시트."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from jobbrief.analysis.risk import DropStats
from jobbrief.config import Settings
from jobbrief.eval.budget import CostCapExceeded, CostGuard, GuardedLLM, guarded, total_cost
from jobbrief.eval.groundedness_rejudge import load_saved_risks, rejudge_suite
from jobbrief.eval_analysis import flip_sheet as fs
from jobbrief.eval_analysis.run_context import build_run_context, index_state, prompt_hashes
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.rag.store import ReportStore
from jobbrief.schemas.brief import RiskAnalysis, RiskItem
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.report import Chunk, ReportRef, RetrievedChunk

CORP = ("가짜회사", "C001")


# --- 비용 상한 --------------------------------------------------------------------------


def test_guard_refuses_call_once_cap_is_reached() -> None:
    fake = FakeLLMClient(["a", "b", "c"])
    (llm,), guard = guarded([fake], 0.001)
    assert guard is not None
    assert llm.complete("s", "u") == "a"
    # 1,000토큰 출력 = $0.01 > 상한 $0.001
    fake.usage.add(0, 1000)
    with pytest.raises(CostCapExceeded) as exc:
        llm.complete("s", "u")
    assert exc.value.spent == pytest.approx(0.01) and exc.value.cap == 0.001
    assert len(fake.calls) == 1  # 거부된 호출은 나가지 않았다


def test_guard_without_cap_passes_clients_through() -> None:
    fake = FakeLLMClient(["a"])
    clients, guard = guarded([fake], None)
    assert guard is None and clients == [fake]


def test_guard_sums_clients_and_counts_shared_counter_once() -> None:
    a, b = FakeLLMClient(["x"]), FakeLLMClient(["y"])
    guard = CostGuard(1.0)
    GuardedLLM(a, guard)
    GuardedLLM(b, guard)
    GuardedLLM(a, guard)  # 같은 클라이언트를 다시 넣어도 한 번만 센다
    a.usage.add(0, 100_000)  # $1.00 중 $1.00
    b.usage.add(0, 50_000)
    assert guard.spent() == pytest.approx(1.5)
    assert total_cost([a, b, a]) == pytest.approx(1.5)
    with pytest.raises(CostCapExceeded):
        guard.check()


def test_guard_rejects_non_positive_cap() -> None:
    with pytest.raises(ValueError):
        CostGuard(0)


def test_guarded_llm_forwards_attributes() -> None:
    fake = FakeLLMClient(["a"])
    wrapped = GuardedLLM(fake, CostGuard(1.0))
    assert wrapped.usage is fake.usage


# --- 색인 헬퍼 ----------------------------------------------------------------------------


def _store(tmp_path: Path) -> ReportStore:
    store = ReportStore(tmp_path / "chroma", "fake:2")
    ref = ReportRef(
        corp_code=CORP[1],
        corp_name=CORP[0],
        rcept_no="r1",
        rcept_dt="20260101",
        report_nm="사업보고서 (2025.12)",
        bsns_year=2025,
    )
    chunks = [
        Chunk(
            chunk_id=f"r1:1:{i}",
            rcept_no="r1",
            section_index=1,
            chunk_index=i,
            section_path=["II. 사업의 내용"],
            text=f"청크{i} 본문 {i * 111}",
            header="[가짜]",
        )
        for i in range(4)
    ]
    store.replace_report(ref, chunks, [[1.0, float(i)] for i in range(4)])
    return store


def test_chunks_by_id_returns_text_and_location(tmp_path: Path) -> None:
    store = _store(tmp_path)
    got = store.chunks_by_id(["r1:1:2", "r1:1:0", "없는id", "r1:1:2"])
    assert sorted(got) == ["r1:1:0", "r1:1:2"]
    assert got["r1:1:2"].text.startswith("청크2 본문")
    assert got["r1:1:2"].corp_code == CORP[1] and "사업의 내용" in got["r1:1:2"].location
    assert store.chunks_by_id([]) == {}


def test_index_state_and_run_context(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.count() == 4
    state = index_state(tmp_path / "chroma", [CORP[1], "없음"])
    assert state["total_chunks"] == 4
    assert state["corps"][CORP[1]] == {"chunks": 4, "rcept_no": "r1", "bsns_year": 2025}
    assert state["corps"]["없음"] == {"chunks": 0}
    assert state["embedding_models"] == ["fake:2"]


def test_prompt_hashes_cover_every_prompt_file_and_ignore_crlf(tmp_path: Path) -> None:
    (tmp_path / "prompts" / "shared").mkdir(parents=True)
    (tmp_path / "prompts" / "shared" / "a.md").write_bytes(b"x\r\ny\r\n")
    (tmp_path / "prompts" / "b.md").write_bytes(b"x\ny\n")
    got = prompt_hashes(tmp_path)
    assert sorted(got) == ["prompts/b.md", "prompts/shared/a.md"]
    assert got["prompts/b.md"] == got["prompts/shared/a.md"]  # LF 정규화 기준


def test_build_run_context_records_conditions() -> None:
    root = Path(__file__).resolve().parents[1]
    ctx = build_run_context(root, model="m", generator_effort="high", judge_effort="high")
    assert len(ctx["git"]["commit"]) == 40 and isinstance(ctx["git"]["dirty"], bool)
    assert ctx["model"] == "m" and ctx["generator_effort"] == "high"
    assert "prompts/shared/judge_groundedness.md" in ctx["prompt_sha256"]
    assert "index" not in ctx  # 색인을 쓰지 않는 평가는 색인 항목이 없다


# --- E4 judge만 재채점 ------------------------------------------------------------------


def _claims(*verdicts: str) -> str:
    return json.dumps(
        {
            "claims": [
                {"claim": f"주장{i}", "verdict": v, "evidence_chunk_id": "r1:1:0", "note": None}
                for i, v in enumerate(verdicts)
            ]
        }
    )


def _save_generation(run_dir: Path, *, chunk_ids: tuple[str, str] = ("r1:1:0", "r1:1:1")) -> None:
    def item(title: str, cid: str) -> RiskItem:
        return RiskItem(
            title=title,
            description=f"{title} 설명",
            citations=[Citation(source_type="business_report", title="II", ref=cid)],
        )

    analysis = RiskAnalysis(
        report_year=2025,
        risks=[item("리스크A", chunk_ids[0])],
        business_direction=[item("방향B", chunk_ids[1])],
    )
    stats = DropStats(raw_items=3, dropped_no_chunk_ids=1)
    path = run_dir / f"groundedness_risks_{CORP[1]}.json"
    run_dir.mkdir(parents=True, exist_ok=True)
    from dataclasses import asdict

    path.write_text(
        json.dumps({"analysis": analysis.model_dump(), "stats": asdict(stats)}, ensure_ascii=False),
        encoding="utf-8",
    )


def test_rejudge_scores_saved_generation_without_generating(tmp_path: Path) -> None:
    store = _store(tmp_path)
    run_dir = tmp_path / "run1"
    _save_generation(run_dir)
    judge = FakeLLMClient([_claims("supported"), _claims("supported", "partial")])
    settings = Settings(llm_model="test-model")
    result, records, texts = rejudge_suite(
        judge, store, run_dir, corps=(CORP,), settings=settings, extra_config={"pass": 2}
    )
    assert [r.item_id for r in records] == [f"{CORP[1]}:risk:1", f"{CORP[1]}:business_direction:1"]
    assert [r.verdict for r in records] == ["supported", "partially_supported"]
    assert len(judge.calls) == 2  # 생성 호출 없이 항목당 judge 1회
    # judge에는 색인에서 복원한 청크 전문이 들어간다
    assert "청크0 본문" in judge.calls[0][1] and "청크1 본문" in judge.calls[1][1]
    assert texts[records[0].item_id][0].startswith("[r1:1:0]")
    m = result.metrics
    assert (m["items_judged"], m["items_supported"]) == (2, 1)
    assert m["raw_items_before_removal"] == 3 and m["missing_citation_items"] == 1  # 저장된 집계
    assert result.config["mode"] == "judge_only" and result.config["pass"] == 2
    assert result.config["source_run_dir"] == "run1"


def test_rejudge_item_ids_match_original_run_format(tmp_path: Path) -> None:
    run_dir = tmp_path / "run1"
    _save_generation(run_dir)
    analysis, stats = load_saved_risks(run_dir, CORP[1])
    assert analysis.report_year == 2025 and stats.raw_items == 3 and stats.dropped == 1


def test_rejudge_refuses_when_cited_chunk_missing_from_index(tmp_path: Path) -> None:
    store = _store(tmp_path)
    run_dir = tmp_path / "run1"
    _save_generation(run_dir, chunk_ids=("r1:1:0", "r1:9:9"))
    with pytest.raises(RuntimeError, match="색인에 없습니다"):
        rejudge_suite(FakeLLMClient([]), store, run_dir, corps=(CORP,), settings=Settings())


def test_rejudge_requires_saved_generation(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with pytest.raises(FileNotFoundError):
        rejudge_suite(FakeLLMClient([]), store, tmp_path / "없는폴더", corps=(CORP,))


# --- 뒤집힌 항목 시트 -------------------------------------------------------------------


def _pass(verdicts: dict[str, str | None]) -> list[dict]:
    return [
        {
            "item_id": k,
            "corp_name": "가",
            "kind": "risk",
            "title": f"제목-{k}",
            "description": f"설명-{k}",
            "chunk_ids": ["r1:1:0", "r1:1:1"],
            "verdict": v,
            "claims": [{"claim": "비밀판정"}],
        }
        for k, v in verdicts.items()
    ]


def test_find_flipped_uses_strict_label_and_skips_judge_errors() -> None:
    p1 = _pass(
        {"a": "supported", "b": "supported", "c": "unsupported", "d": "supported", "e": None}
    )
    p2 = _pass(
        {
            "a": "supported",
            "b": "partially_supported",
            "c": "partially_supported",
            "d": "supported",
            "e": "supported",
        }
    )
    p3 = _pass(
        {
            "a": "supported",
            "b": "supported",
            "c": "unsupported",
            "d": "unsupported",
            "e": "supported",
        }
    )
    info = fs.find_flipped([p1, p2, p3])
    # c: unsupported↔partially_supported는 strict 라벨(둘 다 not supported)로는 안 뒤집힌 것이다
    assert info["flipped"] == ["b", "d"]
    assert info["excluded_errors"] == ["e"]
    assert (info["population"], info["judged"]) == (5, 4)


def test_find_flipped_needs_same_items_and_two_passes() -> None:
    with pytest.raises(ValueError):
        fs.find_flipped([_pass({"a": "supported"})])
    with pytest.raises(ValueError, match="항목 ID 집합"):
        fs.find_flipped([_pass({"a": "supported"}), _pass({"b": "supported"})])


def test_select_items_is_seeded_capped_and_shuffled() -> None:
    ids = [f"i{n:02d}" for n in range(50)]
    first = fs.select_items(ids)
    assert first == fs.select_items(list(reversed(ids)))  # 입력 순서와 무관하게 같은 결과
    assert len(first) == 30 and len(set(first)) == 30 and first != sorted(first)
    small = fs.select_items(ids[:5])
    assert sorted(small) == ids[:5]


def test_write_sheets_hides_judge_info_and_commit_version_has_ids_only(tmp_path: Path) -> None:
    store = _store(tmp_path)
    selected = ["b", "d"]
    records = {r["item_id"]: r for r in _pass({"b": "supported", "d": "unsupported"})}
    need = [c for k in selected for c in records[k]["chunk_ids"]]
    chunks: dict[str, RetrievedChunk] = store.chunks_by_id(need)
    raw_dir = tmp_path / "raw"
    ids_path = tmp_path / "repo" / "sheet_ids.csv"
    paths = fs.write_sheets(selected, records, chunks, raw_dir=raw_dir, ids_path=ids_path)

    judging = paths["judging"].read_text(encoding="utf-8-sig")
    assert "청크0 본문" in judging and "제목-b" in judging  # 판정용엔 청크 전문
    assert "비밀판정" not in judging and "supported" not in judging.split("\n", 1)[1]
    rows = list(csv.DictReader(judging.splitlines()))
    assert [r["sheet_id"] for r in rows] == ["h01", "h02"]
    assert all(r["human_verdict"] == "" for r in rows)

    committed = ids_path.read_text(encoding="utf-8-sig")
    assert "청크0" not in committed and "제목-" not in committed and "설명-" not in committed
    id_rows = list(csv.DictReader(committed.splitlines()))
    assert id_rows[0]["item_id"] == "b" and id_rows[0]["chunk_ids"] == "r1:1:0;r1:1:1"
    assert paths["guide"].exists()


def test_selection_record_notes_truncation(tmp_path: Path) -> None:
    info = {
        "population": 100,
        "judged": 99,
        "flipped": [f"i{n}" for n in range(35)],
        "excluded_errors": ["x"],
    }
    selected = fs.select_items(info["flipped"])
    path = tmp_path / "rec.json"
    fs.write_selection_record(path, info, selected, max_items=30, seed=fs.SEED)
    rec = json.loads(path.read_text(encoding="utf-8"))
    assert (
        rec["truncated"] is True
        and rec["flipped_total"] == 35
        and len(rec["selected_in_sheet_order"]) == 30
    )
    assert rec["seed"] == 20261222
