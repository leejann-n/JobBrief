"""브리프로 서류 준비를 한다: 문항 해석 → 소재 추천 → 문단 개요. `--review`로 초안 첨삭.

예)
  uv run python scripts/documents.py --brief 삼성전자-반도체-공정-데이터-분석-신입-20261211
  uv run python scripts/documents.py --brief <id> --review draft.txt --question q1
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from jobbrief.analysis.experience import ExperienceStore
from jobbrief.analysis.news_policy import strip_news
from jobbrief.config import get_settings
from jobbrief.documents.interpret import interpret_questions
from jobbrief.documents.render import render_documents, render_review
from jobbrief.documents.review import review_essay
from jobbrief.graph.documents_graph import DocumentsDeps, make_documents_graph, run_documents
from jobbrief.graph.state import NODE_LABELS, BriefEvent
from jobbrief.llm.client import AnthropicClient
from jobbrief.logging_setup import setup_logging
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.documents import DocumentsResult

logger = logging.getLogger("documents")


def _print_event(event: BriefEvent) -> None:
    label = NODE_LABELS.get(event.node, event.node)
    if event.status == "start":
        print(f"  ▶ {label} ...", flush=True)
    elif event.status == "done":
        print(f"  ✓ {label} ({event.seconds}초)", flush=True)
    else:
        print(f"  ✗ {label} 실패 ({event.seconds}초): {event.error}", flush=True)


def _load_brief(ref: str, briefs_dir: Path) -> JobBrief:
    """브리프 ID(또는 JSON 경로)로 브리프를 읽는다."""
    path = Path(ref)
    if not path.is_file():
        path = briefs_dir / f"{ref}.json"
    if not path.is_file():
        raise SystemExit(f"브리프를 찾을 수 없습니다: {ref} (찾은 경로: {path})")
    return strip_news(JobBrief.model_validate_json(path.read_text(encoding="utf-8-sig")))


def _run_review(
    args: argparse.Namespace, brief: JobBrief, out_dir: Path, llm: AnthropicClient
) -> int:
    question = next((q for q in brief.posting.essay_questions if q.id == args.question), None)
    if question is None:
        ids = [q.id for q in brief.posting.essay_questions]
        print(f"문항 '{args.question}'이 없습니다. 선택 가능: {ids}")
        return 2
    saved = out_dir / f"{brief.id}.documents.json"
    interpretation = None
    if saved.is_file():
        result = DocumentsResult.model_validate_json(saved.read_text(encoding="utf-8"))
        interpretation = next(
            (i for i in result.interpretations if i.question_id == question.id), None
        )
    if interpretation is None:
        print("저장된 문항 해석이 없어 이 문항만 해석합니다.")
        interpretation = interpret_questions(brief, llm=llm, questions=[question])[0]
    draft = args.review.read_text(encoding="utf-8-sig")
    review = review_essay(question, draft, args.char_limit, interpretation, brief, llm=llm)
    text = render_review(review, question)
    target = out_dir / f"{brief.id}.review-{question.id}.md"
    target.write_text(text, encoding="utf-8")
    # 화면(`ui/state.py`)이 다시 보여 주는 JSON도 같은 이름으로 저장한다
    (out_dir / f"{brief.id}.review-{question.id}.json").write_text(
        review.model_dump_json(indent=2), encoding="utf-8"
    )
    print(text)
    print(f"첨삭 저장: {target}")
    print(
        f"LLM 토큰: in={llm.usage.input_tokens} out={llm.usage.output_tokens} ({llm.usage.calls}회)"
    )
    return 0


def main() -> int:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--brief", required=True, help="브리프 ID(data/user/briefs/{id}.json) 또는 JSON 경로"
    )
    parser.add_argument("--store", type=Path, help="경험 DB 경로(기본 data/user/experiences.json)")
    parser.add_argument("--review", type=Path, help="첨삭할 초안 텍스트 파일")
    parser.add_argument("--question", help="--review와 함께: 첨삭할 문항 ID(예: q1)")
    parser.add_argument("--char-limit", type=int, help="글자 수 제한(기본: 문항의 제한)")
    args = parser.parse_args()
    if bool(args.review) != bool(args.question):
        parser.error("--review와 --question은 함께 써야 합니다")

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    setup_logging()
    settings = get_settings()
    brief = _load_brief(args.brief, settings.user_dir / "briefs")
    out_dir = settings.user_dir / "documents"
    out_dir.mkdir(parents=True, exist_ok=True)
    llm = AnthropicClient()

    if args.review:
        return _run_review(args, brief, out_dir, llm)

    experiences = ExperienceStore(args.store or settings.user_dir / "experiences.json").load()
    graph = make_documents_graph(DocumentsDeps(llm=llm, on_event=_print_event))
    print(f"서류 준비 시작: {brief.posting.company_name} / {brief.posting.job_title}")
    result = run_documents(graph, brief, experiences)
    questions = brief.posting.essay_questions
    (out_dir / f"{brief.id}.documents.json").write_text(
        result.model_dump_json(indent=2), encoding="utf-8"
    )
    md = out_dir / f"{brief.id}.md"
    md.write_text(render_documents(result, questions, experiences, brief), encoding="utf-8")
    print(f"\n서류 준비 마크다운: {md}")
    if result.errors:
        print(f"오류: {result.errors}")
    print(
        f"LLM 토큰: in={llm.usage.input_tokens} out={llm.usage.output_tokens} ({llm.usage.calls}회)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
