"""공고 텍스트 파일을 구조화해 출력한다."""

from __future__ import annotations

import argparse
from pathlib import Path

from jobbrief.analysis.posting import parse_posting, save_posting
from jobbrief.llm.client import AnthropicClient
from jobbrief.logging_setup import setup_logging


def main() -> None:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", required=True, type=Path, help="공고 텍스트 파일")
    parser.add_argument("--json", action="store_true", help="JSON 전체 출력")
    parser.add_argument("--out", type=Path, help="결과 JSON 경로(기본: 공고 파일명.posting.json)")
    parser.add_argument("--no-save", action="store_true", help="JSON 파일을 저장하지 않음")
    args = parser.parse_args()

    setup_logging()
    llm = AnthropicClient()
    posting = parse_posting(args.file.read_text(encoding="utf-8-sig"), llm=llm)
    if not args.no_save:
        out = save_posting(posting, args.out or args.file.with_suffix(".posting.json"))
        print(f"저장: {out}  (analyze_gap.py --posting-json 으로 재사용)")
    if args.json:
        print(posting.model_dump_json(indent=2))
    else:
        print(f"{posting.company_name} / {posting.job_title}  (마감: {posting.deadline})")
        print("주요 업무:", "; ".join(posting.responsibilities))
        for req in posting.requirements:
            mark = "필수" if req.required else "우대"
            print(f'  [{mark}][{req.category}] {req.name}  ← "{req.evidence_text}"')
        for q in posting.essay_questions:
            print(f"  문항 {q.id} ({q.char_limit or '글자수 제한 없음'}): {q.text}")
        print("키워드:", ", ".join(posting.keywords))
    print(f"LLM 토큰: in={llm.usage.input_tokens} out={llm.usage.output_tokens}")


if __name__ == "__main__":
    main()
