"""평가 suite를 실행해 콘솔 표와 `data/eval/results/{date}_{suite}.json`을 만든다."""

from __future__ import annotations

import argparse
import logging
import re
import sys
from collections.abc import Callable
from pathlib import Path

from jobbrief.config import Settings, get_settings
from jobbrief.eval.common import SuiteResult, render_table, save_result
from jobbrief.llm.client import EFFORT_LEVELS
from jobbrief.logging_setup import setup_logging

logger = logging.getLogger("run_eval")


def run_financial(args: argparse.Namespace) -> SuiteResult:
    """E1: 재무 골든셋 비교(LLM 호출 없음)."""
    from jobbrief.db.connection import connect_readonly
    from jobbrief.eval.financial import evaluate_financial, load_golden

    path = (
        Path(args.golden) if args.golden else get_settings().data_dir / "eval/financial_golden.csv"
    )
    conn = connect_readonly()
    try:
        return evaluate_financial(load_golden(path), conn, golden_path=str(path))
    finally:
        conn.close()


def _questions_path(args: argparse.Namespace) -> Path:
    return (
        Path(args.questions)
        if args.questions
        else get_settings().data_dir / "eval/rag_questions.jsonl"
    )


def _run_context(
    settings: Settings, corp_codes: list[str], *, with_index: bool = True, **efforts: str | None
) -> dict:
    """실행 조건 기록(커밋 sha·프롬프트 해시·모델·effort·색인 상태). Phase 14 사전 등록 A."""
    from jobbrief.eval_analysis.run_context import build_run_context

    return build_run_context(
        Path(__file__).resolve().parents[1],
        model=settings.llm_model,
        chroma_dir=settings.chroma_dir if with_index else None,
        corp_codes=corp_codes,
        **efforts,
    )


def run_rag(args: argparse.Namespace) -> SuiteResult:
    """E3: 현재 설정(EMBEDDING_MODEL, CHROMA_DIR)의 색인으로 검색 평가(LLM 호출 없음)."""
    from jobbrief.eval.rag_embedding import run_rag_suite
    from jobbrief.eval.retrieval import load_questions
    from jobbrief.rag.embedder import get_embedder
    from jobbrief.rag.store import ReportStore

    settings = get_settings()
    path = _questions_path(args)
    embedder = get_embedder(settings)
    store = ReportStore(settings.chroma_dir, embedder.name)
    return run_rag_suite(
        load_questions(path),
        store,
        embedder,
        settings,
        build_index=args.build_index,
        questions_path=str(path),
    )


def run_rag_embedding(args: argparse.Namespace) -> SuiteResult:
    """E3 추가: 임베딩 모델 비교(모델마다 별도 프로세스·별도 CHROMA_DIR)."""
    from jobbrief.eval.rag_embedding import DEFAULT_MODELS, compare_models

    models = tuple(args.models.split(",")) if args.models else DEFAULT_MODELS
    return compare_models(
        Path(__file__).resolve(),
        _questions_path(args),
        get_settings(),
        models,
        reuse_main_index_for=args.reuse_main_index_for,
    )


def _tag_suffix(args: argparse.Namespace) -> str:
    """`--result-tag`가 있으면 `_태그`, 없으면 빈 문자열(기본 파일 이름은 그대로)."""
    tag = getattr(args, "result_tag", None)
    return f"_{tag}" if tag else ""


def run_groundedness(args: argparse.Namespace) -> SuiteResult:
    """E4: 4개사 `analyze_risks` 결과를 항목별 LLM-judge로 채점하고 사람 점검 시트를 만든다."""
    import json

    from jobbrief.eval.budget import CostCapExceeded, guarded, total_cost
    from jobbrief.eval.common import today_str
    from jobbrief.eval.groundedness import DEFAULT_CORPS, run_groundedness_suite
    from jobbrief.eval.groundedness_review import (
        blind_path_for,
        sample_for_review,
        write_blind_sheet,
        write_review_sheet,
    )
    from jobbrief.llm.client import AnthropicClient, make_brief_client

    settings = get_settings()
    wanted = set(args.corps.split(",")) if args.corps else None
    corps = tuple(c for c in DEFAULT_CORPS if wanted is None or c[0] in wanted)
    if not corps:
        raise SystemExit(f"--corps에 맞는 회사가 없습니다(가능: {[c[0] for c in DEFAULT_CORPS]})")
    # effort는 생성(리스크 분석)에만 적용하고 judge는 항상 기본값(high)이다.
    generator = make_brief_client(settings, effort=args.effort)
    judge = AnthropicClient(settings)
    (generator_run, judge_run), _ = guarded([generator, judge], args.max_cost)
    raw_dir = Path(args.raw_dir) if args.raw_dir else None
    try:
        result, records, texts = run_groundedness_suite(
            generator_run, judge_llm=judge_run, corps=corps, children_dir=raw_dir
        )
    except CostCapExceeded as exc:
        where = raw_dir or settings.processed_dir / "eval_children"
        raise SystemExit(
            f"{exc}. 끝난 회사의 중간 결과는 {where}에 남았습니다(판정에 쓰지 않음)"
        ) from exc
    result.config["cost_usd"] = round(total_cost([generator, judge]), 4)
    result.config["run_context"] = _run_context(
        settings,
        [code for _, code in corps],
        generator_effort=getattr(generator, "effort", None),
        judge_effort=getattr(judge, "effort", None),
    )
    date = today_str()
    if raw_dir is not None:
        # Phase 14: 원본(변환 전)은 비공개 폴더에만 쓴다. 사람 점검 시트는 만들지 않는다.
        items_path = Path(args.items_out) if args.items_out else raw_dir / "groundedness_items.json"
    else:
        items_path = (
            settings.eval_dir / "results" / f"{date}_groundedness_items{_tag_suffix(args)}.json"
        )
    items_path.parent.mkdir(parents=True, exist_ok=True)
    items_path.write_text(
        json.dumps([r.model_dump() for r in records], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    result.notes.append(f"항목별 판정: {items_path.name}")
    if raw_dir is not None:
        result.notes.append("--raw-dir 사용: 사람 점검 시트는 만들지 않았다(변환 전 원본 보관용)")
        return result
    sheet = settings.eval_dir / f"groundedness_review_{date}{_tag_suffix(args)}.csv"
    sample = sample_for_review(records)
    written = write_review_sheet(sheet, sample, texts)
    blind = blind_path_for(sheet)
    blind_written = write_blind_sheet(blind, sample, texts)
    result.notes.append(
        f"점검 시트(원본) {'생성' if written else '이미 있어 덮어쓰지 않음'}: {sheet.name}"
    )
    result.notes.append(
        f"사람 점검용 blind 시트 {'생성' if blind_written else '이미 있어 덮어쓰지 않음'}: "
        f"{blind.name}"
    )
    return result


def run_groundedness_rejudge(args: argparse.Namespace) -> SuiteResult:
    """E4: 저장된 생성 결과(--raw-dir)를 judge만 다시 돌려 채점한다(유료 LLM 호출, 생성 없음)."""
    import json

    from jobbrief.eval.budget import CostCapExceeded, guarded, total_cost
    from jobbrief.eval.groundedness import DEFAULT_CORPS
    from jobbrief.eval.groundedness_rejudge import rejudge_suite
    from jobbrief.llm.client import AnthropicClient
    from jobbrief.rag.store import ReportStore

    if not args.raw_dir or not args.items_out:
        raise SystemExit(
            "--raw-dir(저장된 생성 결과 폴더)와 --items-out(항목 기록 저장 경로)이 필요합니다"
        )
    settings = get_settings()
    wanted = set(args.corps.split(",")) if args.corps else None
    corps = tuple(c for c in DEFAULT_CORPS if wanted is None or c[0] in wanted)
    judge = AnthropicClient(settings)
    (judge_run,), _ = guarded([judge], args.max_cost)
    store = ReportStore(settings.chroma_dir, settings.embedding_model)
    try:
        result, records, _ = rejudge_suite(
            judge_run, store, Path(args.raw_dir), corps=corps, settings=settings
        )
    except CostCapExceeded as exc:
        raise SystemExit(f"{exc}. 부분 결과는 저장하지 않았고 판정에 쓰지 않습니다") from exc
    result.config["cost_usd"] = round(total_cost([judge]), 4)
    result.config["run_context"] = _run_context(
        settings, [code for _, code in corps], judge_effort=getattr(judge, "effort", None)
    )
    items_path = Path(args.items_out)
    items_path.parent.mkdir(parents=True, exist_ok=True)
    items_path.write_text(
        json.dumps([r.model_dump() for r in records], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    result.notes.append(f"항목별 판정: {items_path.name}")
    return result


def run_groundedness_review(args: argparse.Namespace) -> SuiteResult:
    """E4: 사람이 채운 점검 시트로 judge-사람 일치율 계산(LLM 호출 없음).

    blind 시트(`*_blind.csv`)를 받으면 같은 폴더의 원본 시트와 item_id로 합쳐 채점한다.
    """
    from jobbrief.eval.groundedness_review import evaluate_review

    if not args.review_sheet:
        raise SystemExit("--review-sheet 경로가 필요합니다")
    return evaluate_review(Path(args.review_sheet))


def _newest(pattern: str) -> Path | None:
    """`data/eval/results`에서 패턴에 맞는 가장 최근 파일(날짜 접두어 순)."""
    found = sorted((get_settings().data_dir / "eval" / "results").glob(pattern))
    return found[-1] if found else None


def run_gap_consistency(args: argparse.Namespace) -> SuiteResult:
    """E6: 고정 입력으로 analyze_gap을 쌍마다 N회 실행해 strength 일치율을 잰다(유료 LLM 호출)."""
    import json

    from jobbrief.eval.common import today_str
    from jobbrief.eval.gap_consistency import (
        DEFAULT_N,
        load_experiences,
        load_pairs,
        run_gap_consistency_suite,
    )
    from jobbrief.eval.gap_review import sample_for_review, write_review_sheet
    from jobbrief.llm.client import make_brief_client

    settings = get_settings()
    inputs = settings.data_dir / "eval" / "gap_pilot"
    pairs, experiences = load_pairs(inputs), load_experiences(inputs)
    llm = make_brief_client(settings, effort=args.effort)
    result, outcomes = run_gap_consistency_suite(
        llm,
        pairs,
        experiences,
        n=args.n or DEFAULT_N,
        out_dir=settings.processed_dir / "eval_children",
    )
    result.config["generator_effort"] = llm.effort
    date = today_str()
    out = (
        settings.data_dir
        / "eval"
        / "results"
        / f"{date}_gap_consistency_outputs{_tag_suffix(args)}.json"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps([o.model_dump() for o in outcomes], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    sheet = settings.data_dir / "eval" / f"gap_review_{date}{_tag_suffix(args)}.csv"
    written = write_review_sheet(sheet, sample_for_review(outcomes), pairs, experiences)
    result.notes.append(f"실행별 출력: {out.name}")
    result.notes.append(
        f"사람 채점 시트(judge 점수 없음) {'생성' if written else '이미 있어 덮어쓰지 않음'}: "
        f"{sheet.name}"
    )
    return result


def run_gap_judge(args: argparse.Namespace) -> SuiteResult:
    """E6: 실행별 갭 분석 출력을 루브릭 5축으로 LLM-judge 채점한다(유료 LLM 호출)."""
    import json

    from jobbrief.eval.budget import CostCapExceeded, guarded, total_cost
    from jobbrief.eval.gap_consistency import RunOutcome, load_experiences, load_pairs
    from jobbrief.eval.gap_rubric import load_rubric, run_gap_judge_suite
    from jobbrief.llm.client import AnthropicClient

    settings = get_settings()
    path = Path(args.outputs) if args.outputs else _newest("*_gap_consistency_outputs.json")
    if path is None or not path.exists():
        raise SystemExit("--outputs가 필요합니다(먼저 --suite gap_consistency를 실행하세요)")
    outcomes = [RunOutcome.model_validate(d) for d in json.loads(path.read_text("utf-8"))]
    inputs = settings.data_dir / "eval" / "gap_pilot"
    judge = AnthropicClient(settings)
    (judge_run,), _ = guarded([judge], args.max_cost)
    try:
        result = run_gap_judge_suite(
            judge_run,
            outcomes,
            load_pairs(inputs),
            load_experiences(inputs),
            load_rubric(settings.data_dir / "eval" / "rubrics.md"),
            out_dir=Path(args.raw_dir)
            if args.raw_dir
            else settings.processed_dir / "eval_children",
        )
    except CostCapExceeded as exc:
        raise SystemExit(f"{exc}. 부분 결과는 판정에 쓰지 않습니다") from exc
    result.config["outputs_file"] = path.name
    result.config["cost_usd"] = round(total_cost([judge]), 4)
    result.config["run_context"] = _run_context(
        settings, [], judge_effort=getattr(judge, "effort", None), with_index=False
    )
    return result


def run_gap_review(args: argparse.Namespace) -> SuiteResult:
    """E6: 사람이 채운 갭 채점 시트를 집계하고 judge와 비교한다(LLM 호출 없음)."""
    import json

    from jobbrief.eval.gap_review import evaluate_review

    if not args.review_sheet:
        raise SystemExit("--review-sheet 경로가 필요합니다")
    judge_path = Path(args.judge_result) if args.judge_result else _newest("*_gap_judge.json")
    items = None
    if judge_path is not None and judge_path.exists():
        items = json.loads(judge_path.read_text("utf-8")).get("config", {}).get("items")
    return evaluate_review(Path(args.review_sheet), items)


def run_review_run(args: argparse.Namespace) -> SuiteResult:
    """E7: 샘플 초안 10개를 고정 입력으로 첨삭하고 규칙 위반을 검사한다(유료 LLM 호출).

    사람 채점 시트(정답표·judge 점수 없음, 중립 item_id)도 함께 만든다.
    """
    import json

    from jobbrief.eval.common import today_str
    from jobbrief.eval.review_pilot import load_key, run_review_suite
    from jobbrief.eval.review_sheet import sample_for_sheet, write_sheet
    from jobbrief.llm.client import AnthropicClient

    settings = get_settings()
    pilot = settings.data_dir / "eval" / "review_pilot"
    result, outcomes = run_review_suite(
        AnthropicClient(settings), pilot, out_dir=settings.processed_dir / "eval_children"
    )
    result.config["model"] = settings.llm_model
    key = load_key(pilot)
    specs = {d["id"]: d for d in key["drafts"]}
    by_id = {o.draft_id: o for o in outcomes}
    ok_flaws = {d: s["flaws"] for d, s in specs.items() if by_id[d].review is not None}
    picks = sample_for_sheet(ok_flaws)
    sheet_map = {f"item-{n:02d}": d for n, d in enumerate(picks, 1)}
    posting_by_key = {
        k: json.loads((pilot / "inputs" / f"{k}.json").read_text("utf-8"))["posting"]
        for k in {s["posting"] for s in specs.values()}
    }
    rows = []
    for item, draft_id in sheet_map.items():
        spec = specs[draft_id]
        q = next(
            q
            for q in posting_by_key[spec["posting"]]["essay_questions"]
            if q["id"] == spec["question_id"]
        )
        review = by_id[draft_id].review
        assert review is not None
        rows.append(
            (
                item,
                q["text"],
                q.get("char_limit"),
                (pilot / spec["file"]).read_text("utf-8"),
                review,
            )
        )
    date = today_str()
    out = settings.data_dir / "eval" / "results" / f"{date}_review_run_outputs.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {"sheet_map": sheet_map, "outcomes": [o.model_dump() for o in outcomes]},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    sheet = settings.data_dir / "eval" / f"review_sheet_{date}.csv"
    written = write_sheet(sheet, rows)
    result.notes.append(f"초안별 출력과 시트 매핑: {out.name}")
    state = "생성" if written else "이미 있어 덮어쓰지 않음"
    result.notes.append(f"사람 채점 시트(정답표·judge 점수 없음) {state}: {sheet.name}")
    return result


def run_review_run_v2(args: argparse.Namespace) -> SuiteResult:
    """E7 v2: 같은 초안 10개를 v2 프롬프트·코드 필터로 다시 첨삭한다(유료 LLM 10회, 시트 없음)."""
    import json

    from jobbrief.eval.common import today_str
    from jobbrief.eval.review_pilot import (
        load_input,
        load_key,
        load_specs,
        read_draft,
        run_review_suite,
    )
    from jobbrief.eval.review_v2 import augment_run_result
    from jobbrief.llm.client import AnthropicClient

    settings = get_settings()
    pilot = settings.data_dir / "eval" / "review_pilot"
    out = settings.data_dir / "eval" / "results" / f"{today_str()}_review_run_v2_outputs.json"
    if out.exists():
        raise SystemExit(f"{out.name}이 이미 있습니다(유료 재실행 방지). 지우고 다시 실행하세요")
    result, outcomes = run_review_suite(
        AnthropicClient(settings), pilot, out_dir=settings.processed_dir / "eval_children"
    )
    specs = {s.id: s for s in load_specs(load_key(pilot))}
    inputs = {k: load_input(pilot, k) for k in {s.posting for s in specs.values()}}
    drafts = {i: read_draft(pilot, s) for i, s in specs.items()}
    result = augment_run_result(result, outcomes, specs, inputs, drafts)
    result.config["model"] = settings.llm_model
    result.config["prompt"] = "prompts/documents/essay_reviewer.md (version 2)"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps({"outcomes": [o.model_dump() for o in outcomes]}, ensure_ascii=False, indent=2)
        + "\n",
        encoding="utf-8",
    )
    result.notes.append(f"초안별 출력(원응답 포함): {out.name}")
    return result


def run_review_judge_v2(args: argparse.Namespace) -> SuiteResult:
    """E7 v2: v2 첨삭 출력을 분류·루브릭 judge로 채점하고 v2/v1 정의로 집계한다(유료 20회)."""
    import json

    from jobbrief.eval.review_judge import load_rubric
    from jobbrief.eval.review_judge_v2 import run_review_judge_v2_suite
    from jobbrief.llm.client import AnthropicClient

    settings = get_settings()
    path = Path(args.outputs) if args.outputs else _newest("*_review_run_v2_outputs.json")
    if path is None or not path.exists():
        raise SystemExit("--outputs가 필요합니다(먼저 --suite review_run_v2를 실행하세요)")
    result = run_review_judge_v2_suite(
        AnthropicClient(settings),
        json.loads(path.read_text("utf-8")),
        settings.data_dir / "eval" / "review_pilot",
        load_rubric(settings.data_dir / "eval" / "rubrics.md"),
        out_dir=settings.processed_dir / "eval_children",
    )
    result.config["outputs_file"] = path.name
    result.config["model"] = settings.llm_model
    return result


def run_review_compare(args: argparse.Namespace) -> SuiteResult:
    """E7: v1 대 v2 결과를 한 표로 비교한다(저장된 결과 파일만 읽음, LLM 없음)."""
    import json

    from jobbrief.eval.review_compare import compare

    def load(pattern: str) -> dict:
        path = _newest(pattern)
        if path is None:
            raise SystemExit(f"결과 파일이 없습니다: {pattern}")
        return json.loads(path.read_text("utf-8"))

    v1 = {
        "run": load("*_review_run.json"),
        "recount": load("*_review_recount.json"),
        "judge": load("*_review_judge.json"),
        "fp": load("*_review_fp.json"),
        "outputs": load("*_review_run_outputs.json"),
    }
    v2 = {"run": load("*_review_run_v2.json"), "judge": load("*_review_judge_v2.json")}
    return compare(v1, v2, get_settings().data_dir / "eval" / "review_pilot")


def run_review_recount(args: argparse.Namespace) -> SuiteResult:
    """E7: 저장된 review_run 출력으로 대필 위반·인용 정확도를 다시 센다(LLM 없음)."""
    import json

    from jobbrief.eval.review_recount import recount

    path = Path(args.outputs) if args.outputs else _newest("*_review_run_outputs.json")
    if path is None or not path.exists():
        raise SystemExit("--outputs가 필요합니다(먼저 --suite review_run을 실행하세요)")
    pilot = get_settings().data_dir / "eval" / "review_pilot"
    return recount(json.loads(path.read_text("utf-8")), pilot, source=path.name)


def run_review_fp(args: argparse.Namespace) -> SuiteResult:
    """E7: 라벨이 채워진 오탐 케이스 CSV를 사후 탐색 분석으로 집계한다(LLM 호출 없음)."""
    import json

    from jobbrief.eval.review_fp import analyze, read_cases

    if not args.review_sheet:
        raise SystemExit("--review-sheet에 라벨이 채워진 fp_cases CSV 경로가 필요합니다")
    judge_path = Path(args.judge_result) if args.judge_result else _newest("*_review_judge.json")
    if judge_path is None or not judge_path.exists():
        raise SystemExit("--judge-result가 필요합니다(먼저 --suite review_judge를 실행하세요)")
    sheet = Path(args.review_sheet)
    metrics = json.loads(judge_path.read_text("utf-8"))["metrics"]
    return analyze(read_cases(sheet), metrics, sheet.name)


def _review_outputs(args: argparse.Namespace) -> tuple[Path, dict]:
    """review_run 출력(기본: 가장 최근)을 읽는다."""
    import json

    path = Path(args.outputs) if args.outputs else _newest("*_review_run_outputs.json")
    if path is None or not path.exists():
        raise SystemExit("--outputs가 필요합니다(먼저 --suite review_run을 실행하세요)")
    return path, json.loads(path.read_text("utf-8"))


def run_review_judge(args: argparse.Namespace) -> SuiteResult:
    """E7: 첨삭의 흠 유형을 블라인드로 분류하고 루브릭 5축을 채점한다(유료 LLM 호출 20회)."""
    from jobbrief.eval.review_judge import load_rubric, run_review_judge_suite
    from jobbrief.llm.client import AnthropicClient

    settings = get_settings()
    path, outputs = _review_outputs(args)
    pilot = settings.data_dir / "eval" / "review_pilot"
    result = run_review_judge_suite(
        AnthropicClient(settings),
        outputs,
        pilot,
        load_rubric(settings.data_dir / "eval" / "rubrics.md"),
        out_dir=settings.processed_dir / "eval_children",
    )
    result.config["outputs_file"] = path.name
    result.config["model"] = settings.llm_model
    return result


def run_review_review(args: argparse.Namespace) -> SuiteResult:
    """E7: 사람이 채운 시트를 집계하고 judge와 비교한다(LLM 호출 없음)."""
    import json

    from jobbrief.eval.review_review import evaluate_review_sheet

    if not args.review_sheet:
        raise SystemExit("--review-sheet 경로가 필요합니다")
    _, outputs = _review_outputs(args)
    judge_path = Path(args.judge_result) if args.judge_result else _newest("*_review_judge.json")
    if judge_path is None or not judge_path.exists():
        raise SystemExit("--judge-result가 필요합니다(먼저 --suite review_judge를 실행하세요)")
    items = json.loads(judge_path.read_text("utf-8"))["config"]["items"]
    pilot = get_settings().data_dir / "eval" / "review_pilot"
    return evaluate_review_sheet(Path(args.review_sheet), outputs, items, pilot)


def _parse_plan(text: str | None):  # noqa: ANN202
    """`파일:회수:경로`(쉼표 구분)를 계획으로 바꾼다. 경로는 full 또는 no_data."""
    from jobbrief.eval.performance import DEFAULT_PLAN

    if not text:
        return DEFAULT_PLAN
    plan = []
    for part in text.split(","):
        name, count, path = part.strip().split(":")
        if path not in ("full", "no_data") or int(count) < 1:
            raise SystemExit(f"--plan 형식 오류: {part!r} (파일:회수:full|no_data)")
        plan.append((name, int(count), path))
    return tuple(plan)


def run_performance(args: argparse.Namespace) -> SuiteResult:
    """E8: 가짜 공고로 브리프를 순차 생성하며 시간·토큰·비용을 잰다(유료 LLM 호출)."""
    import tempfile

    from jobbrief.eval.performance import run_performance_suite
    from jobbrief.graph.brief_graph import make_brief_graph, run_brief
    from jobbrief.graph.deps import default_deps
    from jobbrief.llm.client import make_brief_client

    settings = get_settings()
    llm = make_brief_client(settings, effort=args.effort)
    deps = default_deps(llm, ingest=False)  # 색인이 없는 회사가 있어도 색인을 시작하지 않는다
    deps.briefs_dir = Path(tempfile.mkdtemp(prefix="jobbrief_e8_"))  # 사용자 브리프를 건드리지 않음
    graph = make_brief_graph(deps)
    plan = _parse_plan(args.plan)
    postings_dir = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "postings"
    result = run_performance_suite(
        lambda text: run_brief(graph, posting_text=text),
        llm.usage.snapshot,
        postings_dir,
        plan=plan,
        out_dir=settings.processed_dir / "eval_children",
        config={
            "model": settings.llm_model,
            "effort": llm.effort,
            "news_node": "removed",  # 네이버 수집·LLM 요약 없음, DART 공시 목록만
            "ingest": False,
            "experiences": str(settings.user_dir / "experiences.json"),
            "postings_dir": "tests/fixtures/postings",  # 절대경로를 결과에 남기지 않는다
        },
    )
    return result


_FINANCE_FILES = {
    "dev": "finance_qa_dev.jsonl",
    "test": "finance_qa_test.jsonl",
    "ext": "finance_qa_ext.jsonl",  # Phase 14 확장 시험셋(동결)
}


def run_finance_qa_check(args: argparse.Namespace) -> SuiteResult:
    """E2 사전 점검(LLM 없음): 질문의 정답(E1 검증 행)이 DB의 key_metrics와 같은지 본다."""
    from jobbrief.db.connection import connect_readonly
    from jobbrief.db.sandbox import build_sandbox
    from jobbrief.eval.common import today_str
    from jobbrief.eval.finance_qa import check_golden_against_sandbox
    from jobbrief.eval.finance_qa_golden import load_questions
    from jobbrief.eval.financial import load_golden

    eval_dir = get_settings().eval_dir
    golden = load_golden(eval_dir / "financial_golden.csv")
    source = connect_readonly()
    try:
        box = build_sandbox(source)
    finally:
        source.close()
    problems: list[str] = []
    counts: dict[str, int] = {}
    for split, name in _FINANCE_FILES.items():
        questions = load_questions(eval_dir / name)
        counts[f"questions_{split}"] = len(questions)
        problems += [f"[{split}] {p}" for p in check_golden_against_sandbox(questions, golden, box)]
    return SuiteResult(
        suite="finance_qa_check",
        run_date=today_str(),
        metrics={**counts, "mismatches": len(problems), "ok": not problems},
        failures=[{"problem": p} for p in problems],
        notes=[
            "정답은 E1 검증 행(verified=y)에서만 계산하고, 비교 대상은 샌드박스 key_metrics. "
            "LLM 호출 없음(정답-DB 대조만)"
        ],
    )


def run_finance_qa(args: argparse.Namespace) -> SuiteResult:
    """E2: 재무 자연어 질의 평가(유료). 기본은 개발용 세트이고 시험용은 `--split test`로만 돈다."""
    import json

    from jobbrief.db.connection import connect_readonly
    from jobbrief.db.sandbox import build_sandbox
    from jobbrief.eval.common import today_str
    from jobbrief.eval.finance_qa import BudgetExceeded, run_finance_qa_suite
    from jobbrief.eval.finance_qa_golden import AS_OF, load_questions
    from jobbrief.eval.financial import load_golden
    from jobbrief.llm.client import AnthropicClient

    settings = get_settings()
    split, effort = args.split or "dev", args.effort or "medium"
    tag = args.result_tag or f"{split}_{effort}"
    out_dir = settings.eval_dir / "results"
    result_path = out_dir / f"{today_str()}_finance_qa_{tag}.json"
    outputs_path = out_dir / f"{today_str()}_finance_qa_{tag}_outputs.json"
    if result_path.exists() or outputs_path.exists():
        raise SystemExit(
            f"이미 있는 결과입니다: {result_path.name}. 덮어쓰지 않습니다. "
            "다시 돌리려면 --result-tag로 다른 이름을 주세요."
        )
    args.result_tag = tag  # main()이 저장할 때 같은 이름을 쓴다
    files = {"questions": _FINANCE_FILES[split], "golden": "financial_golden.csv"}
    questions = load_questions(settings.eval_dir / files["questions"])
    if args.limit:
        if split != "dev":
            raise SystemExit("--limit은 개발용(dev)에서만 쓸 수 있습니다(시험용은 전체만 판정)")
        questions = questions[: args.limit]
    golden = load_golden(settings.eval_dir / files["golden"])
    source = connect_readonly()
    try:
        box = build_sandbox(source)
    finally:
        source.close()
    llm = AnthropicClient(settings)
    cap = args.max_cost if args.max_cost is not None else 0.6
    try:
        result, runs = run_finance_qa_suite(
            llm,
            box,
            questions,
            golden,
            split=split,
            effort=effort,
            repeat=args.repeat or 1,
            as_of=AS_OF,
            files=files,
            model=settings.llm_model,
            max_cost_usd=cap,
        )
    except BudgetExceeded as exc:
        out_dir.mkdir(parents=True, exist_ok=True)
        partial = outputs_path.with_name(outputs_path.stem + "_PARTIAL.json")
        partial.write_text(json.dumps(exc.runs, ensure_ascii=False, indent=2) + "\n", "utf-8")
        raise SystemExit(f"{exc}. 부분 기록: {partial.name}(판정에 쓰지 않음)") from exc
    out_dir.mkdir(parents=True, exist_ok=True)
    outputs_path.write_text(json.dumps(runs, ensure_ascii=False, indent=2) + "\n", "utf-8")
    result.notes.append(f"질문별 기록: {outputs_path.name}")
    result.config["run_context"] = _run_context(
        settings, [], with_index=False, generator_effort=effort
    )
    return result


# 구현된 suite. 이후 단계에서 posting 등을 여기에 추가한다.
SUITES: dict[str, Callable[[argparse.Namespace], SuiteResult]] = {
    "financial": run_financial,
    "finance_qa_check": run_finance_qa_check,
    "finance_qa": run_finance_qa,
    "rag": run_rag,
    "rag_embedding": run_rag_embedding,
    "groundedness": run_groundedness,
    "groundedness_rejudge": run_groundedness_rejudge,
    "groundedness_review": run_groundedness_review,
    "performance": run_performance,
    "gap_consistency": run_gap_consistency,
    "gap_judge": run_gap_judge,
    "gap_review": run_gap_review,
    "review_run": run_review_run,
    "review_run_v2": run_review_run_v2,
    "review_judge_v2": run_review_judge_v2,
    "review_compare": run_review_compare,
    "review_recount": run_review_recount,
    "review_fp": run_review_fp,
    "review_judge": run_review_judge,
    "review_review": run_review_review,
}
# LLM을 호출하는 suite(--all에서는 비용 확인 없이 돌리지 않는다).
LLM_SUITES: set[str] = {
    "finance_qa",
    "groundedness",
    "groundedness_rejudge",
    "performance",
    "gap_consistency",
    "gap_judge",
    "review_run",
    "review_judge",
    "review_run_v2",
    "review_judge_v2",
}
# 오래 걸리는 suite(모델 로드·재색인). --all에서는 빼고 --suite로 직접 실행한다.
HEAVY_SUITES = {"rag_embedding"}
# 추가 입력(경로)이 필요한 suite. --all에서는 뺀다.
ARG_SUITES = {
    "groundedness_review",
    "gap_review",
    "review_recount",
    "review_review",
    "review_fp",
    "review_compare",
}


def _valid_tag(text: str) -> str:
    """결과 파일 이름에 붙일 태그 검증(경로 문자·공백 금지)."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", text):
        raise argparse.ArgumentTypeError("영문·숫자·-·_ 1~40자만 쓸 수 있습니다")
    return text


def main(argv: list[str] | None = None) -> int:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--suite", help=f"실행할 suite: {', '.join(SUITES)}")
    group.add_argument("--all", action="store_true", help="구현된 suite를 모두 실행")
    parser.add_argument(
        "--golden", help="재무 골든셋 CSV 경로(기본 data/eval/financial_golden.csv)"
    )
    parser.add_argument("--questions", help="RAG 질문셋 JSONL(기본 data/eval/rag_questions.jsonl)")
    parser.add_argument(
        "--build-index",
        action="store_true",
        help="rag: 질문셋의 회사 보고서를 현재 CHROMA_DIR에 먼저 색인(DART 호출, 있으면 건너뜀)",
    )
    parser.add_argument("--models", help="rag_embedding: 비교할 모델(쉼표 구분, 첫 모델이 기준)")
    parser.add_argument(
        "--reuse-main-index-for",
        help="rag_embedding: 이 모델은 기존 CHROMA_DIR 색인을 재사용(색인 속도는 측정 안 됨)",
    )
    parser.add_argument("--corps", help="groundedness: 회사명(쉼표 구분, 기본 4개사 전부)")
    parser.add_argument("--n", type=int, help="gap_consistency: 쌍마다 실행 횟수(기본 5)")
    parser.add_argument(
        "--outputs",
        help="gap_judge·review_recount: 앞 단계 출력 JSON(기본 가장 최근)",
    )
    parser.add_argument("--judge-result", help="gap_review·review_review: judge 결과(기본 최근)")
    parser.add_argument(
        "--plan",
        help="performance: 파일:회수:full|no_data 쉼표 구분(기본 posting_a:4, posting_c_hyundai:4, "
        "posting_b:2)",
    )
    parser.add_argument(
        "--review-sheet",
        help="groundedness_review·gap_review·review_review·review_fp: 사람이 채운 CSV 경로",
    )
    parser.add_argument(
        "--result-tag",
        type=_valid_tag,
        help="결과·부가 파일 이름 뒤에 _태그를 붙여 같은 날 재실행이 기존 파일을 덮어쓰지 않게 한다"
        "(영문·숫자·-·_만). 없으면 기본 이름",
    )
    parser.add_argument(
        "--effort",
        choices=EFFORT_LEVELS,
        help="groundedness·gap_consistency·performance: 생성 호출의 추론 강도(기본은 설정 "
        "LLM_EFFORT_BRIEF, 없으면 high). judge 호출에는 적용하지 않는다",
    )
    parser.add_argument(
        "--split",
        choices=("dev", "test", "ext"),
        help="finance_qa: 질문 세트(기본 dev=개발용 12문항, test=시험용 30문항·동결, "
        "ext=Phase 14 확장 시험셋 40문항·동결)",
    )
    parser.add_argument("--repeat", type=int, help="finance_qa: 질문 세트 반복 횟수(기본 1)")
    parser.add_argument(
        "--limit", type=int, help="finance_qa: 개발용 앞에서 N문항만(비용 실측용, 시험용 불가)"
    )
    parser.add_argument(
        "--max-cost",
        type=float,
        help="이 실행의 LLM 비용 상한(USD). finance_qa는 기본 0.6, groundedness·"
        "groundedness_rejudge·gap_judge는 주지 않으면 상한 없음. "
        "닿으면 멈추고 부분 기록은 판정에 쓰지 않는다",
    )
    parser.add_argument(
        "--raw-dir",
        help="groundedness: 변환 전 원본 산출물(생성 결과·항목 기록)을 이 폴더에만 쓰고 "
        "data/eval에는 쓰지 않는다(사람 점검 시트도 안 만든다). groundedness_rejudge: 저장된 "
        "생성 결과가 있는 폴더. gap_judge: 중간 결과 폴더(Phase 14)",
    )
    parser.add_argument(
        "--items-out",
        help="groundedness(--raw-dir 사용 시)·groundedness_rejudge: 항목별 판정 기록 JSON 경로",
    )
    parser.add_argument("--emit-json", help="결과를 이 경로에 JSON으로 쓰고 저장·출력은 생략")
    args = parser.parse_args(argv)

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    setup_logging()
    skip = LLM_SUITES | HEAVY_SUITES | ARG_SUITES
    names = [n for n in SUITES if n not in skip] if args.all else [args.suite]
    for name in names:
        runner = SUITES.get(name)
        if runner is None:
            print(f"알 수 없거나 아직 구현되지 않은 suite: {name} (구현됨: {', '.join(SUITES)})")
            return 2
        result = runner(args)
        if args.emit_json:
            Path(args.emit_json).write_text(result.model_dump_json(indent=2), encoding="utf-8")
            continue
        path = save_result(result, tag=args.result_tag)
        print(render_table(result))
        print(f"결과 저장: {path}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
