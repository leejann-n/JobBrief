"""E4 judge 반복(3 pass)에서 뒤집힌 항목의 사람 판정 시트를 만든다(LLM 호출 없음).

판정용 시트(청크 전문 포함)는 `--raw-dir`(git 제외 폴더)에,
ID만 남긴 커밋용 시트는 `--ids-out`에 쓴다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from jobbrief.config import get_settings
from jobbrief.eval_analysis import flip_sheet as fs
from jobbrief.rag.store import ReportStore


def main(argv: list[str] | None = None) -> int:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--passes", nargs="+", required=True, help="pass별 항목 기록 JSON(2개 이상)"
    )
    parser.add_argument("--raw-dir", required=True, help="판정용 시트·선택 기록(비공개 폴더)")
    parser.add_argument("--ids-out", required=True, help="ID만 남긴 커밋용 시트 CSV 경로")
    parser.add_argument("--max-items", type=int, default=fs.MAX_ITEMS)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]

    passes = [json.loads(Path(p).read_text(encoding="utf-8")) for p in args.passes]
    info = fs.find_flipped(passes)
    selected = fs.select_items(info["flipped"], max_items=args.max_items)
    records = {str(r["item_id"]): r for r in passes[0]}
    settings = get_settings()
    store = ReportStore(settings.chroma_dir, settings.embedding_model)
    need = [cid for item_id in selected for cid in records[item_id]["chunk_ids"]]
    chunks = store.chunks_by_id(need)
    missing = sorted(set(need) - set(chunks))
    if missing:
        raise SystemExit(f"색인에 없는 인용 청크 {len(missing)}개(예: {missing[:3]})")
    raw_dir = Path(args.raw_dir)
    paths = fs.write_sheets(selected, records, chunks, raw_dir=raw_dir, ids_path=Path(args.ids_out))
    fs.write_selection_record(
        raw_dir / "selection_record.json", info, selected, max_items=args.max_items, seed=fs.SEED
    )
    print(
        f"항목 {info['population']}개 중 판정 있는 {info['judged']}개, "
        f"뒤집힌 {len(info['flipped'])}개, 시트 {len(selected)}개"
    )
    for name, path in paths.items():
        print(f"{name}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
