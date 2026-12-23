"""E9 모의 면접 평가 CLI (사전 등록: docs/EVALUATION.md "E9 모의 면접 사전 등록").

하위 명령(유료는 LLM을 부른다):
- probe   (유료) 단가 실측: 면접관 3회 + 피드백 1회 → 전체 비용 예상(±30% 밖이면 종료 코드 3)
- a       (유료) E9-a: 면접관 첫 반응 48건(3회 × 질문 8 × 답변 2종)
- c       (유료) E9-c: 종단 세션 2판(좋은 답변 지원자·약한 답변 지원자)
- b       (유료) E9-b: 답변 피드백 48건. 누적 비용이 중간 점검 $2.5를 넘으면 거부
- a2      (유료) E9 v2: E9-a만 재실행(프롬프트 한 줄 추가본, 상한 $1, 한 번만). analyze2는 C1~C3
- sheet   (무료) 1회차 16건 사람 판정 시트
- analyze (무료) 코드 검사·Q3·Q5(와 `--human`이 있으면 Q1·Q2·Q4)

원본은 `--raw-dir`(기본 data/processed/e9_raw, git 제외)에만 저장하고,
누적 비용은 거기 `ledger.json`에 쌓는다.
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

logger = logging.getLogger("e9")
ROOT = Path(__file__).resolve().parents[1]
TOTAL_CAP = 7.0  # 사전 등록: 총 상한
CHECKPOINT = 2.5  # 사전 등록: E9-b 직전 누적 중간 점검
FROZEN = {  # docs/EVALUATION.md "동결 기록"
    "data/eval/mock_interview/e9_inputs.json": (
        "a743c2842776b2927e67b987a60a7e867628f5804f394d6a0d8d9af6f066486b"
    ),
    "prompts/interview/mock_interviewer.md": (
        "cf042a254f7e2b445c1c5c9e95174c72eb6414f807162f466541f8257a8dd8a3"
    ),
    "prompts/interview/answer_reviewer.md": (
        "17aae767bc4e99f32e7eaa2533539dce5dc80397e378346c0ca2968871221660"
    ),
}


V2_CAP = 1.0  # E9 v2 사전 등록: 상한 $1
V2_RAW = ROOT / "data/processed/e9_v2_raw"


def _verify_frozen(*, v2: bool = False) -> None:
    """입력·프롬프트가 동결 기록과 같고 추적 파일에 미커밋 변경이 없어야 실행한다.

    v2는 입력만 같은 해시여야 하고, 면접관 프롬프트는 'v1 + 등록된 한 줄'이어야 한다.
    """
    from jobbrief.eval.mock_e9 import v2_prompt_is_v1_plus_registered_line
    from jobbrief.eval_analysis.redact import normalized_bytes
    from jobbrief.eval_analysis.run_context import git_state

    inputs = "data/eval/mock_interview/e9_inputs.json"
    for rel, expected in FROZEN.items():
        if v2 and rel != inputs:
            continue
        actual = hashlib.sha256(normalized_bytes(ROOT / rel)).hexdigest()
        if actual != expected:
            raise SystemExit(f"동결 기록과 다릅니다(그 실행은 무효): {rel}")
    if v2:
        prompt = normalized_bytes(ROOT / "prompts/interview/mock_interviewer.md").decode("utf-8")
        if not v2_prompt_is_v1_plus_registered_line(prompt):
            raise SystemExit("면접관 프롬프트가 'v1 + 등록된 한 줄'이 아닙니다(그 실행은 무효)")
    if git_state(ROOT)["dirty"]:
        raise SystemExit("추적 파일에 커밋되지 않은 변경이 있습니다. 커밋한 뒤 실행하세요")


def _ledger(raw: Path) -> list[dict]:
    path = raw / "ledger.json"
    return json.loads(path.read_text("utf-8")) if path.exists() else []


def _spent(raw: Path) -> float:
    return round(sum(e["cost"] for e in _ledger(raw)), 5)


def _record(raw: Path, stage: str, cost: float, calls: int) -> None:
    entries = _ledger(raw)
    entries.append({"stage": stage, "cost": round(cost, 5), "calls": calls})
    (raw / "ledger.json").write_text(json.dumps(entries, indent=2) + "\n", "utf-8")


def _context(raw: Path, stage: str, client_effort: str) -> None:
    from jobbrief.eval_analysis.run_context import build_run_context

    ctx = build_run_context(
        ROOT,
        model=get_settings().llm_model,
        interviewer_effort="medium",
        feedback_effort=client_effort,
    )
    (raw / f"run_context_{stage}.json").write_text(
        json.dumps(ctx, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )


def _paid(args: argparse.Namespace, stage: str, work, *, v2: bool = False):  # type: ignore[no-untyped-def]
    """공통: 동결 검사 → 비용 가드(총 상한 − 누적) → `work(fx, llm)` → 원장 기록."""
    from jobbrief.eval.budget import CostCapExceeded, guarded, total_cost
    from jobbrief.eval.mock_e9 import load_fixtures
    from jobbrief.llm.client import AnthropicClient

    _verify_frozen(v2=v2)
    raw = V2_RAW if v2 else Path(args.raw_dir)
    cap = V2_CAP if v2 else TOTAL_CAP
    raw.mkdir(parents=True, exist_ok=True)
    spent = _spent(raw)
    if stage == "b" and spent > CHECKPOINT:
        raise SystemExit(
            f"중간 점검: 누적 ${spent:.3f}가 ${CHECKPOINT}를 넘었습니다. 멈추고 보고하세요."
        )
    remaining = cap - spent
    if remaining <= 0:
        raise SystemExit(f"총 상한 ${cap}에 닿았습니다(누적 ${spent:.3f})")
    client = AnthropicClient()
    (llm,), _ = guarded([client], remaining)
    _context(raw, stage, client.effort)
    fx = load_fixtures(ROOT)
    try:
        result = work(fx, llm, raw)
    except CostCapExceeded as exc:
        print(f"{exc}. 저장된 부분 결과는 {raw}에 남았습니다.")  # noqa: T201
        raise SystemExit(2) from exc
    finally:
        _record(raw, stage, total_cost([client]), client.usage.calls)
    print(f"[{stage}] 이번 비용 ${total_cost([client]):.4f}, 누적 ${_spent(raw):.4f}")  # noqa: T201
    return result


def cmd_probe(args: argparse.Namespace) -> int:
    """단가 실측."""
    from jobbrief.eval.mock_e9 import PROBE, PROBE_REVIEW, first_reaction, project_cost, review_one

    def work(fx, llm, raw):  # type: ignore[no-untyped-def]
        reactions = [first_reaction(fx, q, k, llm, round_no=0) for q, k in PROBE]
        review = review_one(fx, PROBE_REVIEW[0], PROBE_REVIEW[1], llm, rep=0)
        probe = {"reactions": reactions, "review": review}
        probe["projection"] = project_cost(probe)
        (raw / "probe.json").write_text(
            json.dumps(probe, ensure_ascii=False, indent=2) + "\n", "utf-8"
        )
        return probe

    probe = _paid(args, "probe", work)
    print(json.dumps(probe["projection"], ensure_ascii=False, indent=2))  # noqa: T201
    return 0 if probe["projection"]["within_30_percent"] else 3


def cmd_a(args: argparse.Namespace) -> int:
    """E9-a."""
    from jobbrief.eval.mock_e9 import run_a

    rows = _paid(args, "a", lambda fx, llm, raw: run_a(fx, llm, raw / "a.json"))
    print(f"E9-a {len(rows)}건 저장")  # noqa: T201
    return 0


def cmd_a2(args: argparse.Namespace) -> int:
    """E9 v2: E9-a만 다시(사전 등록: 프롬프트 한 줄 추가, 상한 $1, 한 번만)."""
    from jobbrief.eval.mock_e9 import run_a

    if (V2_RAW / "a.json").exists():
        raise SystemExit("E9 v2는 한 번만 실행합니다(사전 등록). 이미 a.json이 있습니다")
    rows = _paid(args, "a2", lambda fx, llm, raw: run_a(fx, llm, raw / "a.json"), v2=True)
    print(f"E9 v2 E9-a {len(rows)}건 저장")  # noqa: T201
    return 0


def cmd_analyze2(args: argparse.Namespace) -> int:
    """E9 v2 분석(C1~C3)."""
    from jobbrief.eval_analysis.e9 import v2_result

    out = v2_result(_read(V2_RAW, "a.json")) | {"cost_usd": _spent(V2_RAW)}
    text = json.dumps(out, ensure_ascii=False, indent=2, default=str)
    (V2_RAW / "analysis.json").write_text(text + "\n", "utf-8")
    print(text)  # noqa: T201
    return 0


def cmd_c(args: argparse.Namespace) -> int:
    """E9-c."""
    from jobbrief.eval.mock_e9 import run_session

    def work(fx, llm, raw):  # type: ignore[no-untyped-def]
        path = raw / "c.json"
        sessions = json.loads(path.read_text("utf-8")) if path.exists() else []
        done = {s["persona"] for s in sessions}
        for persona in ("good", "weak"):
            if persona not in done:
                sessions.append(run_session(fx, persona, llm))
                path.write_text(json.dumps(sessions, ensure_ascii=False, indent=2) + "\n", "utf-8")
        return sessions

    sessions = _paid(args, "c", work)
    print(f"E9-c {len(sessions)}판 저장")  # noqa: T201
    return 0


def cmd_b(args: argparse.Namespace) -> int:
    """E9-b."""
    from jobbrief.eval.mock_e9 import run_b

    rows = _paid(args, "b", lambda fx, llm, raw: run_b(fx, llm, raw / "b.json"))
    print(f"E9-b {len(rows)}건 저장")  # noqa: T201
    return 0


def _read(raw: Path, name: str) -> list:
    path = raw / name
    return json.loads(path.read_text("utf-8")) if path.exists() else []


def cmd_sheet(args: argparse.Namespace) -> int:
    """사람 판정 시트(1회차 16건)."""
    from jobbrief.eval_analysis.e9 import build_sheet

    inputs = json.loads((ROOT / "data/eval/mock_interview/e9_inputs.json").read_text("utf-8"))
    paths = build_sheet(_read(Path(args.raw_dir), "a.json"), inputs, Path(args.raw_dir) / "sheet")
    print(f"시트: {paths['sheet']}\n대응표: {paths['map']}")  # noqa: T201
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    """코드 검사·Q3·Q5(와 사람 판정 Q1·Q2·Q4)."""
    from jobbrief.eval_analysis.e9 import (
        code_checks,
        overall_verdict,
        q3,
        q5,
        reaction_summary,
        sheet_report,
    )

    raw = Path(args.raw_dir)
    a, b, c = _read(raw, "a.json"), _read(raw, "b.json"), _read(raw, "c.json")
    out = {
        "cost_usd": _spent(raw),
        "C1_C4": code_checks(a, b, c),
        "Q3": q3(b) if b else None,
        "Q5": q5(a, c),
        "reactions": reaction_summary(a),
    }
    if args.human:
        mapping = json.loads((raw / "sheet" / "sheet_map.json").read_text("utf-8"))
        r23 = _read(raw, "claude_judgments_r23.json")
        out["sheet"] = sheet_report(Path(args.human), mapping, r23)
        out["verdict"] = overall_verdict(out["C1_C4"], out["Q3"], out["Q5"], out["sheet"])
    text = json.dumps(out, ensure_ascii=False, indent=2, default=str)
    (raw / "analysis.json").write_text(text + "\n", "utf-8")
    print(text)  # noqa: T201
    return 0


def main() -> int:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", default=str(ROOT / "data/processed/e9_raw"))
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, fn in (("probe", cmd_probe), ("a", cmd_a), ("c", cmd_c), ("b", cmd_b)):
        sub.add_parser(name).set_defaults(fn=fn)
    sub.add_parser("a2").set_defaults(fn=cmd_a2)
    sub.add_parser("analyze2").set_defaults(fn=cmd_analyze2)
    sub.add_parser("sheet").set_defaults(fn=cmd_sheet)
    an = sub.add_parser("analyze")
    an.add_argument("--human", help="사람이 채운 시트 CSV")
    an.set_defaults(fn=cmd_analyze)
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    setup_logging(get_settings().log_level)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
