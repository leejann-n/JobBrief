"""브리프로 예상 면접 질문을 만들고, 답변 피드백을 받는다.

예)
  uv run python scripts/interview.py --brief 삼성전자-반도체-공정-데이터-분석-신입-20261211
  uv run python scripts/interview.py --brief <id> --essay q2=draft_q2.txt
  uv run python scripts/interview.py --brief <id> --answer 답변.txt --question iq-03
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

from jobbrief.analysis.experience import ExperienceStore
from jobbrief.analysis.news_policy import strip_news, strip_news_questions
from jobbrief.config import get_settings
from jobbrief.graph.interview_graph import InterviewDeps, make_interview_graph, run_interview
from jobbrief.graph.state import NODE_LABELS, BriefEvent
from jobbrief.interview.render import render_answer_review, render_questions
from jobbrief.interview.review import review_answer
from jobbrief.llm.client import AnthropicClient
from jobbrief.logging_setup import setup_logging
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.interview import InterviewResult

logger = logging.getLogger("interview")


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


def _parse_essays(items: list[str]) -> dict[str, str]:
    """`--essay q2=초안.txt` 목록을 {문항 ID: 초안 텍스트}로 읽는다."""
    essays: dict[str, str] = {}
    for item in items:
        qid, sep, path = item.partition("=")
        if not sep or not Path(path).is_file():
            raise SystemExit(f"--essay 형식은 문항ID=파일경로 입니다: {item}")
        essays[qid] = Path(path).read_text(encoding="utf-8-sig")
    return essays


def _run_answer(args: argparse.Namespace, brief: JobBrief, out_dir: Path, store: Path) -> int:
    saved = out_dir / f"{brief.id}.interview.json"
    if not saved.is_file():
        print(f"저장된 질문이 없습니다. 먼저 --brief만으로 질문을 생성하세요: {saved}")
        return 2
    result = strip_news_questions(
        InterviewResult.model_validate_json(saved.read_text(encoding="utf-8"))
    )
    question = next((q for q in result.questions if q.id == args.question), None)
    if question is None:
        print(f"질문 '{args.question}'이 없습니다. 선택 가능: {[q.id for q in result.questions]}")
        return 2
    experiences = ExperienceStore(store).load()
    answer = args.answer.read_text(encoding="utf-8-sig")
    llm = AnthropicClient()
    review = review_answer(question, answer, brief, experiences, llm=llm)
    text = render_answer_review(review, question, experiences)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    target = out_dir / f"{brief.id}.answer-{question.id}-{stamp}.md"
    if target.exists():  # 같은 분에 다시 실행해도 덮어쓰지 않는다
        target = target.with_name(f"{target.stem}-{datetime.now():%S}.md")
    target.write_text(text, encoding="utf-8")
    if result.set_id:  # 화면(`ui/state.py`)이 다시 보여 주는 JSON도 같은 이름으로 저장한다
        review = review.model_copy(update={"set_id": result.set_id})
        json_path = out_dir / f"{brief.id}.answer-{question.id}.{result.set_id}.json"
        json_path.write_text(review.model_dump_json(indent=2), encoding="utf-8")
    print(text)
    print(f"피드백 저장: {target}")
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
    parser.add_argument(
        "--essay", action="append", default=[], help="자소서 초안: 문항ID=파일 (여러 번 가능)"
    )
    parser.add_argument("--n-per-category", type=int, default=3, help="카테고리별 질문 수(기본 3)")
    parser.add_argument("--answer", type=Path, help="피드백받을 답변 텍스트 파일")
    parser.add_argument("--question", help="--answer와 함께: 답변할 질문 ID(예: iq-03)")
    args = parser.parse_args()
    if bool(args.answer) != bool(args.question):
        parser.error("--answer와 --question은 함께 써야 합니다")

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    setup_logging()
    settings = get_settings()
    brief = _load_brief(args.brief, settings.user_dir / "briefs")
    out_dir = settings.user_dir / "interview"
    out_dir.mkdir(parents=True, exist_ok=True)
    store = args.store or settings.user_dir / "experiences.json"

    if args.answer:
        return _run_answer(args, brief, out_dir, store)

    experiences = ExperienceStore(store).load()
    llm = AnthropicClient()
    graph = make_interview_graph(InterviewDeps(llm=llm, on_event=_print_event))
    print(f"면접 준비 시작: {brief.posting.company_name} / {brief.posting.job_title}")
    result = run_interview(
        graph, brief, experiences, _parse_essays(args.essay), args.n_per_category
    )
    (out_dir / f"{brief.id}.interview.json").write_text(
        result.model_dump_json(indent=2), encoding="utf-8"
    )
    md = out_dir / f"{brief.id}.questions.md"
    md.write_text(render_questions(result, experiences), encoding="utf-8")
    print(f"\n질문 {len(result.questions)}개 생성. 마크다운: {md}")
    for note in result.notes:
        print(f"참고: {note}")
    print(
        f"LLM 토큰: in={llm.usage.input_tokens} out={llm.usage.output_tokens} ({llm.usage.calls}회)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
