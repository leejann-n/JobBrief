"""Phase 18 근거 검증 노드 평가 CLI (사전 등록: docs/EVALUATION.md "Phase 18 사전 등록").

하위 명령:
- run     (유료) 회사별 생성(A) → 검증(B) → judge 채점을 한 회차 돌려 `--raw-dir`에 저장한다.
- judge2  (유료) 저장된 회차를 다른 모델 judge(JUDGE_LLM_MODEL)로 다시 채점한다.
- sheet   (무료) 사람 판정 시트(최대 30개)를 만든다.
- analyze (무료) 사전 등록 규칙 S1~S3·G1~G3를 계산한다.
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from jobbrief.config import get_settings
from jobbrief.logging_setup import setup_logging

logger = logging.getLogger("phase18")

# Phase 18 사전 등록 J-6의 단위 상한
RUN_CAP = 2.2
VERIFY_CAP = 0.6
JUDGE2_CAP = 2.5
DEV_CAP = 1.5


def _corps(args: argparse.Namespace) -> list[tuple[str, str]]:
    """`--corp 이름:코드`(여러 번) 또는 기본 E4 4개사."""
    from jobbrief.eval.groundedness import DEFAULT_CORPS

    if not args.corp:
        return list(DEFAULT_CORPS)
    out = []
    for spec in args.corp:
        name, _, code = spec.partition(":")
        if not name or not code:
            raise SystemExit(f"--corp은 '이름:회사코드' 형식입니다: {spec!r}")
        out.append((name, code))
    return out


def _context(corps: list[tuple[str, str]], **efforts: str | None) -> dict:
    from jobbrief.eval_analysis.run_context import build_run_context

    settings = get_settings()
    return build_run_context(
        Path(__file__).resolve().parents[1],
        model=settings.llm_model,
        chroma_dir=settings.chroma_dir,
        corp_codes=[c for _, c in corps],
        **efforts,
    )


def cmd_run(args: argparse.Namespace) -> None:
    """한 회차: 생성(A) → 검증(B) → 채점. 원본은 `--raw-dir`(git 제외 폴더)에만 쓴다."""
    from jobbrief.eval.budget import CostCapExceeded, guarded, total_cost
    from jobbrief.eval.risk_verify import run_paired
    from jobbrief.eval_analysis.phase18 import run_stats
    from jobbrief.llm.client import AnthropicClient, make_brief_client
    from jobbrief.rag.retriever import default_retriever

    settings = get_settings()
    corps = _corps(args)
    raw_dir = Path(args.raw_dir)
    generator = make_brief_client(settings)
    verifier = make_brief_client(settings)
    judge = AnthropicClient(settings)
    (gen_run, ver_run, judge_run), _ = guarded([generator, verifier, judge], args.max_cost)
    (ver_run,), _ = guarded([ver_run], args.verify_cap)
    retriever = default_retriever()
    try:
        items = run_paired(gen_run, ver_run, judge_run, retriever, retriever, corps, raw_dir)
    except CostCapExceeded as exc:
        raise SystemExit(
            f"{exc}. 끝난 회사의 중간 결과는 {raw_dir}에 남았습니다(판정에 쓰지 않음)"
        ) from exc
    verify_seconds = {
        code: json.loads((raw_dir / f"verified_{code}.json").read_text("utf-8")).get(
            "verify_seconds"
        )
        for _, code in corps
        if (raw_dir / f"verified_{code}.json").exists()
    }
    result = {
        "label": args.label,
        "metrics": run_stats([i.model_dump() for i in items]),
        "verify_seconds": verify_seconds,
        "cost_usd": round(total_cost([generator, verifier, judge]), 4),
        "verify_cost_usd": round(total_cost([verifier]), 4),
        "calls": {
            "generator": generator.usage.calls,
            "verifier": verifier.usage.calls,
            "judge": judge.usage.calls,
        },
        "retry_events": {
            "generator": generator.retry_events,
            "verifier": verifier.retry_events,
            "judge": judge.retry_events,
        },
        "run_context": _context(
            corps, generator_effort=generator.effort, judge_effort=judge.effort
        ),
    }
    out = Path(args.result_out) if args.result_out else raw_dir / "result.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {k: result[k] for k in ("metrics", "verify_seconds", "cost_usd")},  # noqa: T201
            ensure_ascii=False,
            indent=2,
        )
    )


def cmd_dev(args: argparse.Namespace) -> None:
    """개발(유료, judge 없음): 개발 회사에서 검증기 출력 형식·삭제 비율을 점검한다.

    효과 판정이 아니다. E4 4개사에는 쓰지 않는다(사전 등록 J-2 2번).
    """
    from jobbrief.eval.budget import CostCapExceeded, guarded, total_cost
    from jobbrief.eval.groundedness import DEFAULT_CORPS
    from jobbrief.eval.risk_verify import run_dev
    from jobbrief.llm.client import make_brief_client
    from jobbrief.rag.retriever import default_retriever

    corps = _corps(args)
    if not args.corp or {code for _, code in corps} & {code for _, code in DEFAULT_CORPS}:
        raise SystemExit("개발은 E4 4개사가 아닌 회사만 쓸 수 있습니다(--corp 이름:코드 필수)")
    settings = get_settings()
    generator = make_brief_client(settings)
    verifier = make_brief_client(settings)
    (gen_run, ver_run), _ = guarded([generator, verifier], args.max_cost)
    retriever = default_retriever()
    try:
        summary = run_dev(
            gen_run,
            ver_run,
            retriever,
            retriever,
            corps,
            Path(args.raw_dir),
            reuse_generation=args.reuse_generation,
        )
    except CostCapExceeded as exc:
        raise SystemExit(f"{exc}. 끝난 회사의 결과만 {args.raw_dir}에 남았습니다") from exc
    print(  # noqa: T201
        json.dumps(
            {"cost_usd": round(total_cost([generator, verifier]), 4), "summary": summary},
            ensure_ascii=False,
            indent=2,
        )
    )


def cmd_judge2(args: argparse.Namespace) -> None:
    """저장된 회차를 다른 모델 judge로 다시 채점한다(A 전체 + B 중 바뀐 항목)."""
    from jobbrief.eval.budget import CostCapExceeded, guarded, total_cost
    from jobbrief.eval.judge_client import make_judge_client
    from jobbrief.eval.risk_verify import judge_arms, load_saved
    from jobbrief.rag.retriever import default_retriever

    settings = get_settings()
    corps = _corps(args)
    raw_dir = Path(args.raw_dir)
    store = default_retriever().store
    judge = make_judge_client(settings)
    (judge_run,), _ = guarded([judge], args.max_cost)
    try:
        for name, code in corps:
            trace, verify, _ = load_saved(raw_dir, code, store)
            items = judge_arms(judge_run, name, code, trace, verify)
            (raw_dir / f"paired2_{code}.json").write_text(
                json.dumps([i.model_dump() for i in items], ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    except CostCapExceeded as exc:
        raise SystemExit(f"{exc}. 끝난 회사의 결과만 {raw_dir}에 남았습니다") from exc
    print(f"judge 모델 {judge.model}, 비용 ${total_cost([judge]):.4f}")  # noqa: T201


def _load_runs(dirs: list[str], prefix: str = "paired") -> list[list[dict]]:
    runs = []
    for d in dirs:
        items: list[dict] = []
        for path in sorted(Path(d).glob(f"{prefix}_*.json")):
            items += json.loads(path.read_text("utf-8"))
        runs.append(items)
    return runs


def cmd_sheet(args: argparse.Namespace) -> None:
    """사람 판정 시트(최대 30개): 바뀐 항목 우선, 시드 고정. arm·judge 정보 없음."""
    from jobbrief.eval_analysis.phase18 import select_audit_sample
    from jobbrief.eval_analysis.phase18_sheet import write_sheets
    from jobbrief.rag.retriever import default_retriever

    runs = _load_runs(args.runs)
    selected = select_audit_sample(runs)
    ids = {
        c for r, i in selected for c in next(x for x in runs[r] if x["item_id"] == i)["chunk_ids"]
    }
    chunks = default_retriever().store.chunks_by_id(sorted(ids))
    paths = write_sheets(
        selected, runs, chunks, raw_dir=Path(args.out_dir), ids_path=Path(args.ids_out)
    )
    print(f"시트 {len(selected)}개: {paths['judging']} / 커밋용 {paths['ids']}")  # noqa: T201


def cmd_analyze(args: argparse.Namespace) -> None:
    """사전 등록 규칙을 계산해 JSON으로 출력한다(LLM 호출 없음)."""
    from jobbrief.eval_analysis.phase18 import judge, read_human_sheet

    runs = _load_runs(args.runs, prefix=args.prefix)
    human = read_human_sheet(Path(args.human)) if args.human else None
    result = judge(runs, human)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))  # noqa: T201


def main() -> None:
    """인자를 읽어 하위 명령을 실행한다."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--raw-dir", required=True)
    run.add_argument(
        "--corp", action="append", help="이름:회사코드 (기본 E4 4개사, 개발은 다른 회사)"
    )
    run.add_argument("--max-cost", type=float, default=RUN_CAP)
    run.add_argument("--verify-cap", type=float, default=VERIFY_CAP)
    run.add_argument("--label", default="")
    run.add_argument("--result-out")
    run.set_defaults(fn=cmd_run)
    dev = sub.add_parser("dev")
    dev.add_argument("--raw-dir", required=True)
    dev.add_argument("--corp", action="append", help="이름:회사코드(E4 4개사 제외, 필수)")
    dev.add_argument("--max-cost", type=float, default=DEV_CAP)
    dev.add_argument("--reuse-generation", action="store_true")
    dev.set_defaults(fn=cmd_dev)
    j2 = sub.add_parser("judge2")
    j2.add_argument("--raw-dir", required=True)
    j2.add_argument("--corp", action="append")
    j2.add_argument("--max-cost", type=float, default=JUDGE2_CAP)
    j2.set_defaults(fn=cmd_judge2)
    sheet = sub.add_parser("sheet")
    sheet.add_argument("--runs", nargs="+", required=True, help="회차 폴더(paired_*.json)")
    sheet.add_argument("--out-dir", required=True, help="판정용 시트 폴더(git 제외)")
    sheet.add_argument("--ids-out", required=True, help="커밋용 ID 시트 경로")
    sheet.set_defaults(fn=cmd_sheet)
    an = sub.add_parser("analyze")
    an.add_argument("--runs", nargs="+", required=True)
    an.add_argument("--prefix", default="paired")
    an.add_argument("--human", help="사람이 채운 ID 시트")
    an.set_defaults(fn=cmd_analyze)
    args = parser.parse_args()
    setup_logging(get_settings().log_level)
    args.fn(args)


if __name__ == "__main__":
    main()
