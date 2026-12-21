"""E8 성능 평가: 계획·집계·비용·중간 저장, 그리고 실제 그래프 연결 스모크(외부 호출 없음)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jobbrief.eval.performance import (
    DEFAULT_PLAN,
    RunRecord,
    cost_usd,
    measure_run,
    percentile_nearest_rank,
    run_performance_suite,
    schedule,
    summarize,
)
from jobbrief.graph.brief_graph import make_brief_graph, run_brief
from jobbrief.llm.client import AnthropicClient, UsageCounter
from jobbrief.schemas.brief import JobBrief
from test_brief_graph import POSTING_TEXT, _db, _deps, _llm


def test_default_plan_is_4_4_2_and_interleaved() -> None:
    order = schedule(DEFAULT_PLAN)
    assert len(order) == 10
    names = [n for n, _ in order]
    assert names[:3] == ["posting_a.txt", "posting_c_hyundai.txt", "posting_b.txt"]
    assert names.count("posting_a.txt") == 4 and names.count("posting_b.txt") == 2
    assert [p for n, p in order if n == "posting_b.txt"] == ["no_data", "no_data"]


def test_percentile_nearest_rank_p95_is_max_for_small_n() -> None:
    assert percentile_nearest_rank([3, 1, 2], 0.95) == 3
    assert percentile_nearest_rank(list(range(1, 11)), 0.95) == 10
    assert percentile_nearest_rank([], 0.95) is None


def test_cost_counts_cache_tokens_separately() -> None:
    base = {"input_tokens": 1_000_000, "output_tokens": 1_000_000}
    assert cost_usd(base) == pytest.approx(12.0)
    assert cost_usd({**base, "cache_read_tokens": 1_000_000}) == pytest.approx(12.1)
    assert cost_usd({**base, "cache_creation_tokens": 1_000_000}) == pytest.approx(14.5)


def test_usage_counter_cache_fields_snapshot_and_reset() -> None:
    u = UsageCounter()
    u.add(10, 5)
    u.add(1, 2, 7, 3)
    snap = u.snapshot()
    assert snap == {
        "calls": 2,
        "input_tokens": 11,
        "output_tokens": 7,
        "cache_read_tokens": 7,
        "cache_creation_tokens": 3,
    }
    u.reset()
    assert all(v == 0 for v in u.snapshot().values())


def test_anthropic_client_records_cache_tokens(settings) -> None:
    class Usage:
        input_tokens = 10
        output_tokens = 5
        cache_read_input_tokens = 40
        cache_creation_input_tokens = None  # SDK가 None을 줄 수 있다

    class Block:
        type = "text"
        text = "x"

    class Resp:
        usage = Usage
        content = [Block()]

    class Messages:
        def create(self, **kw):
            return Resp()

    class SDK:
        messages = Messages()

    c = AnthropicClient(settings, client=SDK())
    c.complete("s", "u")
    assert (c.usage.cache_read_tokens, c.usage.cache_creation_tokens) == (40, 0)


def _brief(avail_full: bool = True, errors: dict[str, str] | None = None) -> JobBrief:
    return JobBrief.model_construct(
        data_availability={"dart": avail_full, "report": avail_full},
        errors=errors or {},
        timings={"company_snapshot": 3.0, "news_digest": 9.0, "risk_analysis": 5.0, "gap": 1.0},
    )


class _Clock:
    def __init__(self, step: float) -> None:
        self.t, self.step = 0.0, step

    def __call__(self) -> float:
        self.t += self.step
        return self.t


def _usage_source(per_run: dict[str, int]):
    state = {k: 0 for k in per_run}

    def snapshot() -> dict[str, int]:
        snap = dict(state)
        for k, v in per_run.items():
            state[k] += (
                v // 2
            )  # 호출 전·후 두 번 불리므로 절반씩 올려 한 회 사용량이 per_run이 된다
        return snap

    return snapshot


def test_measure_run_records_time_usage_and_node_timings() -> None:
    snap = _usage_source(
        {
            "calls": 6,
            "input_tokens": 1000,
            "output_tokens": 200,
            "cache_read_tokens": 0,
            "cache_creation_tokens": 0,
        }
    )
    rec = measure_run(0, "p.txt", "full", lambda t: _brief(), "텍스트", snap, _Clock(30.0))
    assert rec.seconds == 30.0 and rec.cold and rec.clean
    assert rec.usage["calls"] == 3 and rec.usage["cache_read_tokens"] == 0
    assert rec.node_seconds["news_digest"] == 9.0 and rec.observed_path == "full"


def test_measure_run_does_not_swallow_crash() -> None:
    def boom(text: str) -> JobBrief:
        raise RuntimeError("api down")

    rec = measure_run(3, "p.txt", "full", boom, "t", lambda: {"calls": 0}, _Clock(1.0))
    assert rec.crashed and "api down" in rec.crashed and not rec.clean and not rec.cold


def _rec(i: int, secs: float, **kw) -> RunRecord:
    base = {
        "index": i,
        "posting": "a.txt",
        "expected_path": "full",
        "observed_path": "full",
        "cold": i == 0,
        "seconds": secs,
        "node_seconds": {"news_digest": 9.0, "risk_analysis": 5.0},
        "usage": {
            "calls": 6,
            "input_tokens": 50_000,
            "output_tokens": 14_000,
            "cache_read_tokens": 0,
            "cache_creation_tokens": 0,
        },
        "cost_usd": 0.24,
    }
    return RunRecord(**{**base, **kw})


def test_summarize_headline_excludes_bad_runs_and_reports_cold_separately() -> None:
    recs = [
        _rec(0, 120.0),  # 콜드
        _rec(1, 60.0),
        _rec(2, 70.0),
        _rec(3, 5.0, node_errors={"news_digest": "RuntimeError: x"}),  # fallback으로 빨리 끝남
        _rec(4, 4.0, observed_path="no_data"),  # 기대와 다른 경로
        _rec(5, 0.5, crashed="RuntimeError: y", observed_path=None),
        _rec(6, 20.0, posting="b.txt", expected_path="no_data", observed_path="no_data"),
    ]
    res = summarize(recs)
    m = res.metrics
    assert m["runs"] == 7 and m["runs_crashed"] == 1
    assert m["runs_with_node_errors"] == 1 and m["runs_path_mismatch"] == 1
    assert m["full_runs"] == 3 and m["full_p50_seconds"] == 70.0 and m["full_max_seconds"] == 120.0
    assert m["full_warm_runs"] == 2 and m["full_warm_p50_seconds"] == 65.0
    assert m["passed"] is True and m["warm_passed"] is True
    assert m["no_data_runs"] == 1 and m["no_data_p50_seconds"] == 20.0
    assert m["total_cache_read_tokens"] == 0 and m["total_cache_creation_tokens"] == 0
    assert len(res.failures) == 3  # node 오류, 경로 불일치, 크래시
    assert any("가짜 공고 기준" in n for n in res.notes)
    assert res.breakdown["병렬 구간 최장 노드(회수)"]["news_digest"] == 3.0


def test_summarize_fails_target_when_slow() -> None:
    res = summarize([_rec(0, 200.0), _rec(1, 100.0), _rec(2, 95.0)])
    assert res.metrics["passed"] is False and res.metrics["warm_passed"] is False


def test_summarize_without_full_runs_has_no_verdict() -> None:
    res = summarize([_rec(0, 1.0, crashed="x", observed_path=None)])
    assert res.metrics["passed"] is None and res.metrics["full_p50_seconds"] is None


def test_suite_saves_intermediate_file_each_run(tmp_path: Path) -> None:
    postings = tmp_path / "postings"
    postings.mkdir()
    (postings / "posting_a.txt").write_text("공고", encoding="utf-8")
    seen: list[int] = []
    out = tmp_path / "children"

    def run(text: str) -> JobBrief:
        saved = out / "performance_runs.json"
        seen.append(len(json.loads(saved.read_text("utf-8"))) if saved.exists() else 0)
        return _brief()

    result = run_performance_suite(
        run, lambda: {"calls": 0}, postings, plan=(("posting_a.txt", 3, "full"),), out_dir=out
    )
    assert seen == [0, 1, 2]  # 회차마다 앞선 결과가 이미 저장돼 있다
    assert len(json.loads((out / "performance_runs.json").read_text("utf-8"))) == 3
    assert result.metrics["runs"] == 3 and result.config["order"] == ["posting_a.txt"] * 3


def test_real_graph_smoke_records_calls_and_zero_cache(tmp_path: Path) -> None:
    _db(tmp_path / "t.db", [("00000001", "가상전자", "000001")], ["00000001"])
    llm = _llm()
    deps = _deps(tmp_path, llm)
    graph = make_brief_graph(deps)
    postings = tmp_path / "postings"
    postings.mkdir()
    (postings / "posting_a.txt").write_text(POSTING_TEXT, encoding="utf-8")
    result = run_performance_suite(
        lambda text: run_brief(graph, posting_text=text),
        llm.usage.snapshot,
        postings,
        plan=(("posting_a.txt", 2, "full"),),
    )
    assert result.metrics["runs_crashed"] == 0 and result.metrics["full_runs"] == 2
    assert result.metrics["calls_per_run_mean"] == 5  # 공시 목록은 LLM을 부르지 않는다
    assert result.metrics["total_cache_read_tokens"] == 0
    assert "gap_analysis" in result.breakdown["노드별 p50 초(전체 경로)"]
