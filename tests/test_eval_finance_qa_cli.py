"""`run_eval.py --suite finance_qa`: 중복 결과 거부, 비용 상한, 기본값, 사전 점검(돈을 쓰지 않는다)."""

# ruff: noqa: E501

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path

import pytest

import jobbrief.config
from jobbrief.config import Settings
from jobbrief.db.connection import connect
from jobbrief.eval.common import today_str
from jobbrief.llm.fake import FakeLLMClient
from test_finance_qa import VALUE_PLAN
from test_safe_sql import A, _add_year

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_eval.py"
HEADER = "corp_code,corp_name,year,fs_div,verified,revenue,operating_income,net_income,net_income_owners,total_liabilities,total_equity,unit,source_note"
QUESTIONS = [
    {
        "id": "d01",
        "type": "single",
        "question": "가나전자 2025 영업이익",
        "expect": {
            "cells": [
                {"kind": "value", "corp": "가나전자", "year": 2025, "metric": "operating_income"}
            ],
            "max_rows": 1,
        },
    },
]


def _load_script():  # noqa: ANN202
    spec = importlib.util.spec_from_file_location("run_eval_script_fqa", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def env(settings: Settings, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    """임시 data 폴더(DB·골든·질문 파일)와 패치된 설정을 갖춘 실행 환경."""
    conn = connect(settings.db_path)
    conn.execute(
        "INSERT INTO companies (corp_code, corp_name, corp_name_eng, induty_code) VALUES (?,?,?,?)",
        (A, "가나전자(주)", "GANA", "26"),
    )
    _add_year(conn, A, 2025, 1200, 180, 150, 450, 900)
    conn.commit()
    conn.close()
    settings.eval_dir.mkdir(parents=True, exist_ok=True)
    (settings.eval_dir / "financial_golden.csv").write_text(
        f"{HEADER}\n{A},가나전자,2025,CFS,y,1200,180,150,150,450,900,KRW,테스트용 가짜\n",
        encoding="utf-8",
    )
    for name in ("finance_qa_dev.jsonl", "finance_qa_test.jsonl", "finance_qa_ext.jsonl"):
        (settings.eval_dir / name).write_text(
            "\n".join(json.dumps(q, ensure_ascii=False) for q in QUESTIONS) + "\n", encoding="utf-8"
        )
    monkeypatch.setattr(jobbrief.config, "get_settings", lambda: settings)
    script = _load_script()
    monkeypatch.setattr(script, "get_settings", lambda: settings)
    return script, settings


def _args(**kw: object) -> argparse.Namespace:
    base = {
        "split": None,
        "effort": None,
        "result_tag": None,
        "max_cost": None,
        "repeat": None,
        "limit": None,
    }
    return argparse.Namespace(**{**base, **kw})


def _fake_client(monkeypatch: pytest.MonkeyPatch, llm: FakeLLMClient) -> None:
    monkeypatch.setattr("jobbrief.llm.client.AnthropicClient", lambda _settings: llm)


def test_defaults_are_dev_split_medium_effort_and_an_automatic_tag(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, settings = env
    _fake_client(monkeypatch, FakeLLMClient([VALUE_PLAN]))
    args = _args()
    result = script.run_finance_qa(args)
    assert result.config["split"] == "dev" and result.config["effort"] == "medium"
    assert args.result_tag == "dev_medium"  # main()이 이 이름으로 저장한다
    assert result.metrics["correct"] == 1 and "accuracy_target_met" not in result.metrics
    out = list((settings.eval_dir / "results").glob("*_finance_qa_dev_medium_outputs.json"))
    assert len(out) == 1 and json.loads(out[0].read_text("utf-8"))[0][0]["id"] == "d01"


def test_test_split_judges_the_preregistered_targets(env, monkeypatch: pytest.MonkeyPatch) -> None:
    script, _ = env
    _fake_client(monkeypatch, FakeLLMClient([VALUE_PLAN]))
    result = script.run_finance_qa(_args(split="test", effort="high"))
    assert result.config["split"] == "test" and result.config["effort"] == "high"
    assert result.metrics["accuracy_target_met"] is True


def test_an_existing_result_is_never_overwritten(env, monkeypatch: pytest.MonkeyPatch) -> None:
    script, settings = env
    results = settings.eval_dir / "results"
    results.mkdir(parents=True, exist_ok=True)
    existing = results / f"{today_str()}_finance_qa_dev_medium.json"
    existing.write_text("{}", encoding="utf-8")
    llm = FakeLLMClient([VALUE_PLAN])
    _fake_client(monkeypatch, llm)
    with pytest.raises(SystemExit, match="덮어쓰지 않습니다"):
        script.run_finance_qa(_args())
    assert not llm.calls  # LLM을 부르기 전에 거부한다(돈을 쓰지 않는다)
    assert existing.read_text("utf-8") == "{}"
    script.run_finance_qa(_args(result_tag="dev_medium_r2"))  # 다른 이름이면 실행된다


def test_the_cost_cap_stops_before_the_next_question_and_marks_the_record_partial(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, settings = env
    llm = FakeLLMClient([VALUE_PLAN])
    llm.usage.add(10_000_000, 0)  # $20를 이미 쓴 상태 → 첫 질문 전에 멈춘다
    _fake_client(monkeypatch, llm)
    with pytest.raises(SystemExit, match="상한"):
        script.run_finance_qa(_args(max_cost=0.5))
    results = settings.eval_dir / "results"
    assert not llm.calls
    assert list(results.glob("*_PARTIAL.json"))
    assert not list(results.glob("*_finance_qa_dev_medium.json"))  # 판정용 결과는 만들지 않는다


def test_limit_runs_only_the_first_dev_questions_and_is_refused_for_the_test_split(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, _ = env
    _fake_client(monkeypatch, FakeLLMClient([VALUE_PLAN]))
    result = script.run_finance_qa(_args(limit=1, result_tag="cal"))
    assert result.metrics["total"] == 1
    with pytest.raises(SystemExit, match="개발용"):
        script.run_finance_qa(_args(split="test", limit=1, result_tag="cal_t"))


def test_precheck_suite_confirms_the_golden_matches_the_database(env) -> None:
    script, _ = env
    result = script.run_finance_qa_check(_args())
    assert result.metrics["mismatches"] == 0 and result.metrics["ok"] is True


def test_finance_qa_is_a_paid_suite_excluded_from_all_but_the_precheck_is_free() -> None:
    script = _load_script()
    assert "finance_qa" in script.LLM_SUITES and "finance_qa" in script.SUITES
    assert "finance_qa_check" in script.SUITES and "finance_qa_check" not in script.LLM_SUITES
