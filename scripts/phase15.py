"""Phase 15 평가 CLI (사전 등록: docs/EVALUATION.md "Phase 15 사전 등록").

하위 명령(유료는 LLM을 부른다. 순서: questions → b2 → sheet → analyze):
- questions  (유료) J6: 데모 브리프 2개 × 2세트 질문 생성
- b2         (유료) E9-b2: 답변 피드백 48건
- sheet      (무료) J6 사람 판정 시트 15건
- analyze    (무료) C4 판정과, `--human`(채운 시트)이 있으면 J6 판정

원본은 `--raw-dir`(기본 data/processed/phase15_raw, git 제외)에 저장하고 누적 비용은 거기
`ledger.json`에 쌓는다. 두 유료 명령을 합쳐 상한 $4다. 저장된 건은 다시 부르지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from pathlib import Path

from jobbrief.config import get_settings
from jobbrief.logging_setup import setup_logging

logger = logging.getLogger("phase15")
ROOT = Path(__file__).resolve().parents[1]
CAP = 4.0  # 사전 등록: 총 상한
INPUTS = "data/eval/mock_interview/e9_inputs.json"
INPUTS_SHA = "a743c2842776b2927e67b987a60a7e867628f5804f394d6a0d8d9af6f066486b"
BASELINE = "data/eval/results/mock_interview/2026-12-23_e9_b_feedback.json"


def _verify() -> None:
    """입력이 동결 기록과 같고, 프롬프트가 등록한 모양이고, 커밋되지 않은 변경이 없어야 한다."""
    from jobbrief.eval.phase15 import prompt_is_v1_plus_registered_line
    from jobbrief.eval_analysis.redact import normalized_bytes
    from jobbrief.eval_analysis.run_context import git_state

    if hashlib.sha256(normalized_bytes(ROOT / INPUTS)).hexdigest() != INPUTS_SHA:
        raise SystemExit(f"동결 기록과 다릅니다(그 실행은 무효): {INPUTS}")
    prompt = normalized_bytes(ROOT / "prompts/interview/answer_reviewer.md").decode("utf-8")
    if not prompt_is_v1_plus_registered_line(prompt):
        raise SystemExit("answer_reviewer가 'v1 + 등록된 한 줄'이 아닙니다(그 실행은 무효)")
    if git_state(ROOT)["dirty"]:
        raise SystemExit("추적 파일에 커밋되지 않은 변경이 있습니다. 커밋한 뒤 실행하세요")


def _read(raw: Path, name: str) -> list:
    path = raw / name
    return json.loads(path.read_text("utf-8")) if path.exists() else []


def _spent(raw: Path) -> float:
    return round(sum(e["cost"] for e in _read(raw, "ledger.json")), 5)


def _paid(raw: Path, stage: str, work):  # type: ignore[no-untyped-def]
    """동결 검사 → 비용 가드(상한 − 누적) → `work(llm)` → 원장 기록."""
    from jobbrief.eval.budget import CostCapExceeded, guarded, total_cost
    from jobbrief.eval_analysis.run_context import build_run_context
    from jobbrief.llm.client import AnthropicClient

    _verify()
    raw.mkdir(parents=True, exist_ok=True)
    spent = _spent(raw)
    if spent >= CAP:
        raise SystemExit(f"총 상한 ${CAP}에 닿았습니다(누적 ${spent:.3f})")
    client = AnthropicClient()
    (llm,), _ = guarded([client], CAP - spent)
    context = build_run_context(ROOT, model=get_settings().llm_model, effort=client.effort)
    (raw / f"run_context_{stage}.json").write_text(
        json.dumps(context, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    try:
        return work(llm)
    except CostCapExceeded as exc:
        print(f"{exc}. 저장된 부분 결과는 {raw}에 남았습니다.")  # noqa: T201
        raise SystemExit(2) from exc
    finally:
        entries = _read(raw, "ledger.json")
        entries.append(
            {"stage": stage, "cost": round(total_cost([client]), 5), "calls": client.usage.calls}
        )
        (raw / "ledger.json").write_text(json.dumps(entries, indent=2) + "\n", "utf-8")
        print(f"[{stage}] 이번 비용 ${total_cost([client]):.4f}, 누적 ${_spent(raw):.4f}")  # noqa: T201


def cmd_questions(raw: Path, args: argparse.Namespace) -> None:
    """J6 질문 생성."""
    from jobbrief.eval.phase15 import load_demo_briefs, run_questions

    briefs = load_demo_briefs(ROOT)
    rows = _paid(
        raw, "questions", lambda llm: run_questions(briefs, ROOT, llm, raw / "questions.json")
    )
    print(f"질문 {len(rows)}세트 저장")  # noqa: T201


def cmd_b2(raw: Path, args: argparse.Namespace) -> None:
    """E9-b2."""
    from jobbrief.eval.mock_e9 import load_fixtures
    from jobbrief.eval.phase15 import run_b2

    fx = load_fixtures(ROOT)
    rows = _paid(raw, "b2", lambda llm: run_b2(fx, llm, raw / "b2.json"))
    print(f"E9-b2 {len(rows)}건 저장")  # noqa: T201


def cmd_sheet(raw: Path, args: argparse.Namespace) -> None:
    """J6 사람 판정 시트."""
    from jobbrief.eval.phase15 import build_sheet

    paths = build_sheet(_read(raw, "questions.json"), ROOT, raw / "sheet")
    print(f"시트: {paths['sheet']}\n경험: {paths['experiences']}")  # noqa: T201


def cmd_analyze(raw: Path, args: argparse.Namespace) -> None:
    """C4·J6 판정."""
    from jobbrief.eval.phase15 import analyze_c4, analyze_j6

    baseline = json.loads((ROOT / BASELINE).read_text("utf-8"))
    out = {"cost_usd": _spent(raw), "C4": analyze_c4(_read(raw, "b2.json"), baseline)}
    if args.human:
        sets = _read(raw, "questions.json")
        out["J6"] = analyze_j6(Path(args.human), sets, raw / "sheet" / "j6_map.json", ROOT)
    text = json.dumps(out, ensure_ascii=False, indent=2)
    (raw / "analysis.json").write_text(text + "\n", "utf-8")
    print(text)  # noqa: T201


def main() -> int:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", default=str(ROOT / "data/processed/phase15_raw"))
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, fn in (("questions", cmd_questions), ("b2", cmd_b2), ("sheet", cmd_sheet)):
        sub.add_parser(name).set_defaults(fn=fn)
    an = sub.add_parser("analyze")
    an.add_argument("--human", help="사람이 채운 J6 시트 CSV")
    an.set_defaults(fn=cmd_analyze)
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    setup_logging(get_settings().log_level)
    args.fn(Path(args.raw_dir), args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
