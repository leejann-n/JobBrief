"""Phase 14 분석 노트북을 실행해 .ipynb(결과 포함)와 정적 리포트(docs/analysis/)를 만든다.

노트북 원본은 `notebooks/phase14_eval_analysis.py`(`# %%` 셀 형식)이고, 실행 결과가 들어간
`.ipynb`와 `docs/analysis/REPORT.md`·`figures/`는 모두 여기서 생성한다(직접 고치지 않는다).
평가 결과 파일을 읽기만 하며 LLM·네트워크를 쓰지 않는다. 필요: `uv sync --group analysis`.

  uv run python scripts/build_analysis.py
"""

from __future__ import annotations

import argparse
import logging
import re
from pathlib import Path

import nbformat
from nbconvert import MarkdownExporter
from nbconvert.preprocessors import ExecutePreprocessor

from jobbrief.demo_data import scan_risks

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "notebooks" / "phase14_eval_analysis.py"
NOTEBOOK = ROOT / "notebooks" / "phase14_eval_analysis.ipynb"
REPORT_DIR = ROOT / "docs" / "analysis"
logger = logging.getLogger("build_analysis")

HEADER = (
    "<!-- 자동 생성 파일: scripts/build_analysis.py가 notebooks/phase14_eval_analysis.py를 "
    "실행해 만듭니다. 직접 고치지 마세요. -->\n\n"
)


def parse_cells(source: str) -> list[tuple[str, str]]:
    """`# %%` 셀 형식 텍스트를 (종류, 내용) 목록으로 나눈다. 종류는 markdown 또는 code."""
    chunks = re.split(r"^# %%(.*)$", source, flags=re.MULTILINE)
    cells: list[tuple[str, str]] = []
    for tag, body in zip(chunks[1::2], chunks[2::2], strict=True):
        body = body.strip("\n")
        if "[markdown]" in tag:
            text = "\n".join(re.sub(r"^# ?", "", line) for line in body.splitlines())
            cells.append(("markdown", text.strip()))
        elif body.strip():
            cells.append(("code", body))
    return cells


def build_notebook(source: str) -> nbformat.NotebookNode:
    """셀 형식 텍스트에서 노트북 객체를 만든다."""
    nb = nbformat.v4.new_notebook()
    for kind, text in parse_cells(source):
        cell = (
            nbformat.v4.new_markdown_cell(text)
            if kind == "markdown"
            else nbformat.v4.new_code_cell(text)
        )
        nb.cells.append(cell)
    nb.metadata["kernelspec"] = {
        "name": "python3",
        "display_name": "Python 3",
        "language": "python",
    }
    return nb


def execute(nb: nbformat.NotebookNode) -> None:
    """저장소 루트를 작업 폴더로 노트북을 실행한다(실행 시간 메타데이터는 남기지 않는다).

    경고 같은 stderr 출력에는 로컬 절대경로가 들어갈 수 있어 결과에서 뺀다.
    """
    ep = ExecutePreprocessor(timeout=900, kernel_name="python3", record_timing=False)
    ep.preprocess(nb, {"metadata": {"path": str(ROOT)}})
    for cell in nb.cells:
        if cell.cell_type == "code":
            cell.outputs = [
                o for o in cell.outputs if not (o.output_type == "stream" and o.name == "stderr")
            ]


def find_risks(texts: dict[str, str]) -> list[str]:
    """생성 파일 본문에서 로컬 경로·키·이메일 같은 위험 패턴(공개 데이터 검사와 같은 규칙)."""
    return [
        f"{name}: {kind}"
        for name, text in texts.items()
        for kind in scan_risks(text, extra_names=_local_names())
    ]


def _local_names() -> list[str]:
    """이 PC의 사용자 이름(경로에 들어갈 수 있는 값)."""
    import getpass

    return [n for n in (getpass.getuser(),) if len(n) >= 3]


def export_report(nb: nbformat.NotebookNode, out_dir: Path) -> None:
    """실행된 노트북에서 입력 코드를 뺀 마크다운 리포트와 그림 파일을 쓴다."""
    exporter = MarkdownExporter()
    exporter.exclude_input = True
    body, resources = exporter.from_notebook_node(nb, resources={"output_files_dir": "figures"})
    figures = out_dir / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    for old in figures.glob("output_*.png"):
        old.unlink()
    for name, data in resources.get("outputs", {}).items():
        (out_dir / name).write_bytes(data)
    (out_dir / "REPORT.md").write_bytes((HEADER + body.strip() + "\n").encode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    nb = build_notebook(SOURCE.read_text(encoding="utf-8"))
    logger.info("노트북 셀 %d개 실행", len(nb.cells))
    execute(nb)
    risks = find_risks({"notebook": nbformat.writes(nb)})
    if risks:
        logger.error("위험 패턴이 있어 저장하지 않습니다: %s", risks)
        return 1
    text = nbformat.writes(nb)
    NOTEBOOK.write_bytes((text if text.endswith("\n") else text + "\n").encode("utf-8"))  # LF
    export_report(nb, REPORT_DIR)
    report_risks = find_risks({"REPORT.md": (REPORT_DIR / "REPORT.md").read_text(encoding="utf-8")})
    if report_risks:
        logger.error("리포트에 위험 패턴이 있습니다: %s", report_risks)
        return 1
    print(f"저장: {NOTEBOOK.relative_to(ROOT)}, {REPORT_DIR.relative_to(ROOT)}/REPORT.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
