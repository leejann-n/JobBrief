"""기존 E4 점검 시트에서 blind 시트(judge 열 없음, 청크 전문)를 만든다. LLM 호출 없음.

사용: uv run python scripts/make_blind_sheet.py --sheet data/eval/groundedness_review_2026-12-15.csv

원본 시트는 읽기만 한다. 항목은 원본 시트의 item_id 그대로, 청크 전문은 인덱스 검색으로 복원한다.
복원한 청크의 앞부분이 원본 시트에 적힌 청크와 다르면(색인이 바뀐 경우 등) 오류로 멈춘다.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

from jobbrief.config import get_settings
from jobbrief.eval.groundedness import ItemRecord
from jobbrief.eval.groundedness_review import (
    CHUNK_CHARS,
    blind_path_for,
    rebuild_chunk_texts,
    write_blind_sheet,
)
from jobbrief.rag.retriever import default_retriever


def main() -> int:
    """원본 시트 → blind 시트."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sheet", required=True, help="원본 점검 시트 CSV 경로")
    args = ap.parse_args()
    sheet = Path(args.sheet)
    m = re.search(r"(\d{4}-\d{2}-\d{2})", sheet.name)
    if not m:
        raise SystemExit("시트 이름에서 날짜(YYYY-MM-DD)를 찾지 못했습니다")
    items = get_settings().eval_dir / "results" / f"{m.group(1)}_groundedness_items.json"
    all_records = [ItemRecord(**d) for d in json.loads(items.read_text(encoding="utf-8"))]
    with sheet.open(newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    by_id = {r.item_id: r for r in all_records}
    unknown = [r["item_id"] for r in rows if r["item_id"] not in by_id]
    if unknown:
        raise SystemExit(f"항목 JSON에 없는 item_id: {unknown}")
    sample = [by_id[r["item_id"]] for r in rows]
    texts = rebuild_chunk_texts(sample, default_retriever())
    for row in rows:  # 복원 검증: 원본 시트의 (잘린) 청크 = 복원한 전문의 앞부분
        want = "\n---\n".join(t[:CHUNK_CHARS] for t in texts[row["item_id"]])
        if want != row["cited_chunks"]:
            raise SystemExit(f"{row['item_id']}: 복원한 청크가 원본 시트와 다릅니다")
    out = blind_path_for(sheet)
    if not write_blind_sheet(out, sample, texts):
        raise SystemExit(f"이미 있어 덮어쓰지 않음: {out}")
    sys.stdout.write(f"생성: {out} ({len(sample)}행)\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
