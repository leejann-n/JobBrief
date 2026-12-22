"""`run_eval.py` Phase 14 연결: --raw-dir(원본은 비공개 폴더에만), --max-cost, 재채점 입력 검사."""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path

import pytest

from jobbrief.config import Settings
from jobbrief.eval.common import SuiteResult
from jobbrief.eval.groundedness import ItemRecord
from jobbrief.llm.fake import FakeLLMClient

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_eval.py"


def _load_script():  # noqa: ANN202
    spec = importlib.util.spec_from_file_location("run_eval_script_p14", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def env(settings: Settings, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    script = _load_script()
    monkeypatch.setattr(script, "get_settings", lambda: settings)
    return script, settings


def _args(**kw: object) -> argparse.Namespace:
    base = {
        "effort": "high",
        "corps": "삼성전자",
        "max_cost": None,
        "raw_dir": None,
        "items_out": None,
        "result_tag": None,
    }
    return argparse.Namespace(**{**base, **kw})


def _fake_suite(calls: list[dict]):  # noqa: ANN202
    def fake(llm, retriever=None, *, judge_llm=None, corps=(), settings=None, children_dir=None):  # noqa: ANN001, ANN202
        calls.append({"children_dir": children_dir, "llm": llm, "judge": judge_llm})
        rec = ItemRecord(
            item_id="c:risk:1",
            corp_name="삼성전자",
            kind="risk",
            title="t",
            description="d",
            chunk_ids=["x"],
            verdict="supported",
        )
        result = SuiteResult(suite="groundedness", run_date="2026-12-22", metrics={}, config={})
        return result, [rec], {"c:risk:1": ["x"]}

    return fake


def test_groundedness_with_raw_dir_writes_only_to_raw_dir(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    script, settings = env
    calls: list[dict] = []
    monkeypatch.setattr("jobbrief.eval.groundedness.run_groundedness_suite", _fake_suite(calls))
    monkeypatch.setattr("jobbrief.llm.client.AnthropicClient", lambda _s: FakeLLMClient([]))
    monkeypatch.setattr(
        "jobbrief.llm.client.make_brief_client", lambda _s, effort=None: FakeLLMClient([])
    )
    raw = tmp_path / "raw"
    result = script.run_groundedness(_args(raw_dir=str(raw), max_cost=1.5))
    assert calls[0]["children_dir"] == raw
    assert (raw / "groundedness_items.json").exists()
    # 기존 경로(점검 시트·결과 폴더)에는 아무것도 쓰지 않는다
    assert not list(settings.eval_dir.glob("groundedness_review_*"))
    assert not (settings.eval_dir / "results").exists()
    assert result.config["cost_usd"] == 0
    ctx = result.config["run_context"]
    assert len(ctx["git"]["commit"]) == 40 and "generator_effort" in ctx and "index" in ctx
    assert any("점검 시트는 만들지 않았다" in n for n in result.notes)


def test_groundedness_wraps_clients_with_cost_guard(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    script, _ = env
    calls: list[dict] = []
    monkeypatch.setattr("jobbrief.eval.groundedness.run_groundedness_suite", _fake_suite(calls))
    monkeypatch.setattr("jobbrief.llm.client.AnthropicClient", lambda _s: FakeLLMClient([]))
    monkeypatch.setattr(
        "jobbrief.llm.client.make_brief_client", lambda _s, effort=None: FakeLLMClient([])
    )
    script.run_groundedness(_args(raw_dir=str(tmp_path / "r"), max_cost=1.5))
    assert type(calls[0]["llm"]).__name__ == "GuardedLLM"
    assert type(calls[0]["judge"]).__name__ == "GuardedLLM"
    calls.clear()
    script.run_groundedness(_args(raw_dir=str(tmp_path / "r2"), max_cost=None))
    assert type(calls[0]["llm"]).__name__ == "FakeLLMClient"  # 상한이 없으면 그대로


def test_groundedness_cap_exceeded_stops_with_message(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from jobbrief.eval.budget import CostCapExceeded

    script, _ = env

    def boom(*a: object, **k: object) -> None:
        raise CostCapExceeded(1.6, 1.5)

    monkeypatch.setattr("jobbrief.eval.groundedness.run_groundedness_suite", boom)
    monkeypatch.setattr("jobbrief.llm.client.AnthropicClient", lambda _s: FakeLLMClient([]))
    monkeypatch.setattr(
        "jobbrief.llm.client.make_brief_client", lambda _s, effort=None: FakeLLMClient([])
    )
    with pytest.raises(SystemExit, match="상한"):
        script.run_groundedness(_args(raw_dir=str(tmp_path / "r"), max_cost=1.5))


def test_rejudge_requires_raw_dir_and_items_out(env) -> None:
    script, _ = env
    with pytest.raises(SystemExit, match="--raw-dir"):
        script.run_groundedness_rejudge(_args())


def test_phase14_suites_are_registered_and_excluded_from_all() -> None:
    script = _load_script()
    assert "groundedness_rejudge" in script.SUITES
    assert "groundedness_rejudge" in script.LLM_SUITES
    assert json.dumps(sorted(script.LLM_SUITES)).count("gap_judge") == 1
