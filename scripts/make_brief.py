"""공고 + 경험 DB로 지원 준비 브리프(JobBrief)를 만든다."""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import time
from pathlib import Path
from typing import Any

from jobbrief.analysis.experience import ExperienceStore
from jobbrief.analysis.posting import load_posting
from jobbrief.graph.brief_graph import CompanySelectionRequired, make_brief_graph, run_brief
from jobbrief.graph.deps import default_deps
from jobbrief.graph.render import render_markdown
from jobbrief.graph.state import NODE_LABELS, BriefEvent
from jobbrief.llm.client import make_brief_client
from jobbrief.logging_setup import setup_logging

logger = logging.getLogger("make_brief")


def _print_event(event: BriefEvent) -> None:
    label = NODE_LABELS.get(event.node, event.node)
    if event.status == "start":
        print(f"  ▶ {label} ...", flush=True)
    elif event.status == "done":
        print(f"  ✓ {label} ({event.seconds}초)", flush=True)
    else:
        print(f"  ✗ {label} 실패 ({event.seconds}초): {event.error}", flush=True)


def _choose_interactively(request: dict[str, Any]) -> str | None:
    """후보 번호를 입력받는다. 0 = 해당 없음(DART 데이터 없이 진행)."""
    if not sys.stdin.isatty():
        raise CompanySelectionRequired(request)
    candidates = request["candidates"]
    print(f"\n'{request['company_name']}' 후보가 여러 개입니다:")
    print("  0. 해당 없음 (DART 데이터 없이 진행)")
    for i, c in enumerate(candidates, start=1):
        print(f"  {i}. {c['corp_name']} ({c['stock_code'] or '비상장'}) {c['corp_code']}")
    while True:
        raw = input("번호 선택> ").strip()
        if raw.isdigit() and 0 <= int(raw) <= len(candidates):
            return None if raw == "0" else candidates[int(raw) - 1]["corp_code"]
        print("목록의 번호를 입력하세요.")


def _warm_up_embedder(retriever: Any) -> threading.Thread:
    """임베딩 모델 로드(약 12초)를 공고 분석 등과 겹치도록 백그라운드에서 미리 한다."""

    def run() -> None:
        try:
            retriever.embedder.embed_query("워밍업")
        except Exception:
            logger.exception("임베딩 모델 사전 로드 실패(무시)")

    thread = threading.Thread(target=run, name="embedder-warmup", daemon=True)
    thread.start()
    return thread


def main() -> int:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--posting", type=Path, help="공고 텍스트 파일")
    source.add_argument("--posting-json", type=Path, help="parse_posting.py가 저장한 JSON")
    parser.add_argument("--corp-code", help="DART 고유번호(지정하면 회사 검색·선택 생략)")
    parser.add_argument("--store", type=Path, help="경험 DB 경로(기본 data/user/experiences.json)")
    parser.add_argument(
        "--out", type=Path, help="마크다운 저장 경로(기본 data/user/briefs/{id}.md)"
    )
    parser.add_argument(
        "--no-ingest", action="store_true", help="없는 회사 데이터를 적재·색인하지 않음"
    )
    args = parser.parse_args()

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    setup_logging()
    llm = make_brief_client()
    deps = default_deps(llm, ingest=not args.no_ingest, on_event=_print_event)
    if args.store:
        deps.experience_store = ExperienceStore(args.store)
    if deps.retriever is not None:
        _warm_up_embedder(deps.retriever)

    graph = make_brief_graph(deps)
    started = time.perf_counter()
    print("브리프 생성 시작")
    try:
        if args.posting_json:
            brief = run_brief(
                graph,
                posting=load_posting(args.posting_json),
                corp_code_override=args.corp_code,
                choose=_choose_interactively,
            )
        else:
            brief = run_brief(
                graph,
                posting_text=args.posting.read_text(encoding="utf-8-sig"),
                corp_code_override=args.corp_code,
                choose=_choose_interactively,
            )
    except CompanySelectionRequired as exc:
        print(f"\n{exc}")
        return 2
    elapsed = time.perf_counter() - started

    out = args.out or deps.briefs_dir / f"{brief.id}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_markdown(brief, deps.experience_store.load()), encoding="utf-8")
    print(f"\n브리프 JSON: {deps.briefs_dir / (brief.id + '.json')}")
    print(f"브리프 마크다운: {out}")
    print(f"데이터 가용성: {brief.data_availability}")
    if brief.errors:
        print(f"오류: {brief.errors}")
    print(f"총 소요: {elapsed:.1f}초  노드별: {brief.timings}")
    print(
        f"LLM 토큰: in={llm.usage.input_tokens} out={llm.usage.output_tokens} ({llm.usage.calls}회)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
