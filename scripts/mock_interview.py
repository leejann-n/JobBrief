"""모의 면접(대화 루프): 저장된 예상 질문에서 5개를 골라 면접관과 대화하고, 끝나면 피드백을 받는다.

먼저 `scripts/interview.py --brief <id>`로 예상 질문을 만들어 두어야 한다. 한 판의 기록은
`data/user/interview/{브리프 ID}.mock-{시각}.json`에 턴마다 저장된다(이어하기용).

예)
  uv run python scripts/mock_interview.py --brief 삼성전자-반도체-공정-데이터-분석-신입-20261211
  (답변은 한 줄씩 입력, 빈 줄은 무시, Ctrl+D/Ctrl+Z로 중단하면 기록은 남는다)
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from jobbrief.analysis.experience import ExperienceStore
from jobbrief.analysis.news_policy import strip_news, strip_news_questions
from jobbrief.config import get_settings
from jobbrief.interview.mock import MAX_ANSWER_CHARS, MockSession
from jobbrief.interview.mock_select import DEFAULT_COUNT, select_questions
from jobbrief.interview.mock_store import save_record
from jobbrief.interview.render import render_answer_review
from jobbrief.llm.client import AnthropicClient
from jobbrief.logging_setup import setup_logging
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.interview import InterviewResult, MockSummary

logger = logging.getLogger("mock_interview")


def _load_brief(ref: str, briefs_dir: Path) -> JobBrief:
    """브리프 ID(또는 JSON 경로)로 브리프를 읽는다."""
    path = Path(ref)
    if not path.is_file():
        path = briefs_dir / f"{ref}.json"
    if not path.is_file():
        raise SystemExit(f"브리프를 찾을 수 없습니다: {ref} (찾은 경로: {path})")
    return strip_news(JobBrief.model_validate_json(path.read_text(encoding="utf-8-sig")))


def _load_questions(brief: JobBrief, out_dir: Path) -> InterviewResult:
    """저장된 예상 질문 세트. 없으면 만드는 방법을 알려 주고 끝낸다."""
    saved = out_dir / f"{brief.id}.interview.json"
    if not saved.is_file():
        raise SystemExit(
            f"저장된 예상 질문이 없습니다. 먼저 질문을 만드세요: "
            f"uv run python scripts/interview.py --brief {brief.id}"
        )
    return strip_news_questions(
        InterviewResult.model_validate_json(saved.read_text(encoding="utf-8"))
    )


def _read_answer() -> str | None:
    """답변 한 줄을 읽는다. 빈 줄은 다시 묻고, 입력이 끊기면 None."""
    while True:
        try:
            line = input("나> ").strip()
        except EOFError:
            return None
        if line:
            return line[:MAX_ANSWER_CHARS]


def _print_summary(summary: MockSummary, result: InterviewResult, store: ExperienceStore) -> None:
    """종합 의견과 질문별 피드백을 글로 출력한다."""
    by_id = {q.id: q for q in result.questions}
    experiences = store.load()
    print("\n=== 면접 종료 · 종합 의견 ===")  # noqa: T201
    print(f"답변한 질문 {summary.answered}개 · 꼬리 질문 {summary.follow_ups_asked}번")  # noqa: T201
    print(f"항목별 평균(5점): {summary.average_scores}")  # noqa: T201
    print(f"가장 약한 항목: {summary.weakest_axis}")  # noqa: T201
    for problem in summary.common_improvements:
        print(f"- 반복된 지적: {problem}")  # noqa: T201
    for review in summary.reviews:
        print("\n" + render_answer_review(review, by_id[review.question_id], experiences))  # noqa: T201
    for qid, message in summary.errors.items():
        print(f"! {qid} 피드백 실패: {message}")  # noqa: T201


def main() -> int:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--brief", required=True, help="브리프 ID 또는 JSON 경로")
    parser.add_argument("--store", type=Path, help="경험 DB 경로(기본 data/user/experiences.json)")
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT, help="준비 질문 수(기본 5)")
    args = parser.parse_args()

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    setup_logging()
    settings = get_settings()
    brief = _load_brief(args.brief, settings.user_dir / "briefs")
    out_dir = settings.user_dir / "interview"
    result = _load_questions(brief, out_dir)
    store = ExperienceStore(args.store or settings.user_dir / "experiences.json")
    llm = AnthropicClient()
    session = MockSession(brief, select_questions(result.questions, args.count), llm=llm)

    turn = session.start()
    while True:
        print(f"\n면접관> {turn.text}")  # noqa: T201
        save_record(out_dir, session.to_record(set_id=result.set_id))
        answer = _read_answer()
        if answer is None:
            print("\n입력이 끊겨 중단합니다. 기록은 저장되어 있습니다.")  # noqa: T201
            return 1
        nxt = session.answer(answer)
        if nxt is None:
            break
        turn = nxt
    save_record(out_dir, session.to_record(set_id=result.set_id))
    print("\n피드백을 만드는 중… (약 1분)")  # noqa: T201
    summary = session.summarize(store.load())
    path = save_record(out_dir, session.to_record(set_id=result.set_id, summary=summary))
    _print_summary(summary, result, store)
    print(f"\n기록 저장: {path}")  # noqa: T201
    print(  # noqa: T201
        f"LLM 토큰: in={llm.usage.input_tokens} out={llm.usage.output_tokens} ({llm.usage.calls}회)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
