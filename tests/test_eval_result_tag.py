"""`--result-tag`: 같은 날 재실행이 기존 결과를 덮어쓰지 않게 하되 기본 이름은 그대로 둔다."""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path

import pytest

from jobbrief.eval.common import SuiteResult, save_result

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_eval.py"


def _load_script():  # noqa: ANN202
    spec = importlib.util.spec_from_file_location("run_eval_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _result(value: float) -> SuiteResult:
    return SuiteResult(suite="demo", run_date="2026-01-02", metrics={"v": value})


def test_default_name_is_unchanged_and_same_day_rerun_overwrites(tmp_path: Path) -> None:
    first = save_result(_result(1.0), tmp_path)
    second = save_result(_result(2.0), tmp_path)
    assert first == second and first.name == "2026-01-02_demo.json"
    assert json.loads(first.read_text("utf-8"))["metrics"]["v"] == 2.0


def test_tag_keeps_both_runs(tmp_path: Path) -> None:
    base = save_result(_result(1.0), tmp_path)
    tagged = save_result(_result(2.0), tmp_path, tag="after_b")
    assert tagged.name == "2026-01-02_demo_after_b.json" and tagged != base
    assert json.loads(base.read_text("utf-8"))["metrics"]["v"] == 1.0  # 기존 파일은 그대로
    assert json.loads(tagged.read_text("utf-8"))["metrics"]["v"] == 2.0


def test_cli_tag_validation_and_suffix() -> None:
    script = _load_script()
    assert script._valid_tag("e4-after_b") == "e4-after_b"
    for bad in ("", "a/b", "..", "한글", "x y", "a" * 41):
        with pytest.raises(argparse.ArgumentTypeError):
            script._valid_tag(bad)
    assert script._tag_suffix(argparse.Namespace(result_tag="t1")) == "_t1"
    assert script._tag_suffix(argparse.Namespace(result_tag=None)) == ""
    assert script._tag_suffix(argparse.Namespace()) == ""  # 옵션이 없는 호출도 기본 이름
