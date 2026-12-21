"""이력서에서 경험을 추출해 경험 DB(data/user/experiences.json)에 반영한다."""

from __future__ import annotations

import argparse
from pathlib import Path

from jobbrief.analysis.experience import ExperienceStore, extract_experiences, load_resume
from jobbrief.config import get_settings
from jobbrief.llm.client import AnthropicClient
from jobbrief.logging_setup import setup_logging


def main() -> None:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resume", required=True, type=Path, help=".txt/.md/.pdf 이력서")
    parser.add_argument("--store", type=Path, help="경험 DB 경로(기본 data/user/experiences.json)")
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="매칭된 경험의 내용을 교체하고 사라진 경험을 삭제(기본은 병합: 기존 내용 보존)",
    )
    args = parser.parse_args()

    setup_logging()
    store = ExperienceStore(args.store or get_settings().user_dir / "experiences.json")
    llm = AnthropicClient()
    extracted = extract_experiences(load_resume(args.resume), llm=llm)
    result = store.merge(extracted, overwrite=args.overwrite)
    print(f"경험 {len(result)}개 저장: {store.path}")
    for e in result:
        print(f"  {e.id}  [{e.type}] {e.title}  ({e.period or '기간 미상'})")
        for r in e.results:
            print(f"        결과: {r}")
    print(f"LLM 토큰: in={llm.usage.input_tokens} out={llm.usage.output_tokens}")


if __name__ == "__main__":
    main()
