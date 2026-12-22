"""Phase 14 공개 전 발췌 변환·검사 (EVALUATION.md "Phase 14 사전 등록" A).

보고서 원문은 로컬 Chroma 색인에서 읽는다(읽기 전용, LLM·네트워크 호출 없음).

  uv run python scripts/phase14_redact.py check data/eval/results           # 커밋된 파일 검사
  uv run python scripts/phase14_redact.py convert --raw 원본.json ... \\
      --out-dir data/eval/results --record-name 2026-12-23_e4_rep1 --strip-keys chunk_text
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from jobbrief.config import get_settings  # noqa: E402
from jobbrief.eval_analysis import files, redact  # noqa: E402
from jobbrief.rag.store import ReportStore  # noqa: E402

logger = logging.getLogger("phase14_redact")


def _grams() -> set[str]:
    settings = get_settings()
    docs = ReportStore(settings.chroma_dir, settings.embedding_model).all_documents()
    if not docs:
        raise SystemExit("색인된 사업보고서가 없습니다. 먼저 build_index.py로 색인하세요.")
    logger.info("원문 청크 %d개로 검사 색인 생성", len(docs))
    return redact.build_gram_index(docs)


def main(argv: list[str] | None = None) -> int:
    """CLI 진입점. 문제가 있으면 1을 돌려준다."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    chk = sub.add_parser("check", help="파일·폴더를 커밋 전 검사(70자 연속 일치, 200자 snippet)")
    chk.add_argument("paths", nargs="+", type=Path)
    chk.add_argument(
        "--fixed-input",
        action="store_true",
        help="평가 고정 입력(gap_pilot 등, 발췌 200자 허용): 70자 검사를 끄고 snippet만 본다",
    )
    conv = sub.add_parser("convert", help="결과 JSON을 변환해 out-dir에 쓴다(원본은 그대로)")
    conv.add_argument("--raw", nargs="+", type=Path, required=True)
    conv.add_argument("--out-dir", type=Path, required=True)
    conv.add_argument("--record-name", required=True, help="변환 기록 파일 이름의 앞부분")
    conv.add_argument("--strip-keys", default="", help="제거할 청크 본문 키(쉼표 구분)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    grams = _grams()
    if args.cmd == "check":
        targets = files.iter_files(args.paths)
        problems = files.check_files(args.paths, grams, check_quotes=not args.fixed_input)
        for name, found in problems.items():
            for line in found:
                print(f"{name}: {line}")
        print(f"검사한 파일 {len(targets)}개, 문제 있는 파일 {len(problems)}개")
        return 1 if problems else 0
    keys = [k for k in args.strip_keys.split(",") if k]
    record = files.convert_json_files(
        args.raw, args.out_dir, grams, strip=keys, record_name=args.record_name
    )
    print(
        f"변환 {len(record['files'])}개, 줄인 구간 {record['shortened_spans']}, "
        f"뺀 키 {record['stripped_keys']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
