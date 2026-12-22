"""Phase 14 분석 리포트·노트북: 오래된 결과를 보여 주지 않고 공개해도 안전한지 검사."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

from jobbrief.demo_data import scan_risks
from jobbrief.eval_analysis import analyses
from jobbrief.eval_analysis.redact import file_sha256, file_size

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "docs" / "analysis" / "REPORT.md"
NOTEBOOK = ROOT / "notebooks" / "phase14_eval_analysis.ipynb"
SOURCE = ROOT / "notebooks" / "phase14_eval_analysis.py"

pytestmark = pytest.mark.skipif(not REPORT.exists(), reason="리포트 아직 없음")


def test_report_input_hashes_match_current_result_files() -> None:
    """부록의 파일 해시가 지금 결과 파일과 같다(결과가 바뀌었는데 리포트를 안 만들었으면 실패)."""
    rows = re.findall(
        r"^\| (\S+\.json) \| ([0-9a-f]{12}) \| (\d+) \|$", REPORT.read_text("utf-8"), re.M
    )
    assert len(rows) >= 20
    for name, short, size in rows:
        path = analyses.RESULTS / name
        assert path.exists(), name
        assert file_sha256(path).startswith(short), f"{name}: 리포트가 오래됨 → build_analysis.py"
        assert file_size(path) == int(size)


def test_report_figures_exist() -> None:
    links = re.findall(r"!\[[^\]]*\]\((figures/[^)]+)\)", REPORT.read_text("utf-8"))
    assert links
    assert all((REPORT.parent / link).is_file() for link in links)


def test_report_and_notebook_have_no_risk_patterns_or_stderr() -> None:
    """로컬 경로·키·이메일 등 위험 패턴이 없고, 경고(stderr) 출력이 남아 있지 않다."""
    report = REPORT.read_text("utf-8")
    nb_text = NOTEBOOK.read_text("utf-8")
    assert scan_risks(report) == [] and scan_risks(nb_text) == []
    nb = json.loads(nb_text)
    streams = [
        o.get("name")
        for c in nb["cells"]
        if c["cell_type"] == "code"
        for o in c.get("outputs", [])
        if o.get("output_type") == "stream"
    ]
    assert "stderr" not in streams
    assert "Warning" not in report  # 경고 문구가 리포트에 섞이지 않았다


def test_notebook_matches_source_cells() -> None:
    """ipynb의 코드 셀이 원본(.py)의 코드와 같다(원본만 고치고 다시 안 만들었으면 실패)."""
    spec = importlib.util.spec_from_file_location(
        "build_analysis", ROOT / "scripts/build_analysis.py"
    )
    pytest.importorskip("nbformat")
    pytest.importorskip("nbconvert")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    expected = [t for kind, t in module.parse_cells(SOURCE.read_text("utf-8")) if kind == "code"]
    nb = json.loads(NOTEBOOK.read_text("utf-8"))
    actual = ["".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code"]
    assert actual == expected
