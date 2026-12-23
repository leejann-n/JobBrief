"""Phase 18 사람 판정 시트(사전 등록 J-4): 최대 30개, 판정 3지선다.

- 한 행 = B 항목 1개. 열은 번호 · 판정할 문장 · 관련 청크 부분 · 판정 · 메모 순으로 나란히 둔다.
- arm(검증 전/후)·judge 판정·검증기 결과·삭제 구간은 시트에 없다. 순서는 시드로 섞여 있다.
- 판정용 시트는 사업보고서 원문을 담으므로 git 제외 폴더에만 둔다. 커밋용은 항목 ID만 담는다.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from jobbrief.eval_analysis.phase18 import MAX_SAMPLE, SAMPLE_SEED
from jobbrief.schemas.report import RetrievedChunk

JUDGE_COLUMNS = ["번호", "판정할 문장", "관련 청크 부분", "판정(1·2·3)", "메모"]
ID_COLUMNS = ["sheet_id", "run", "item_id", "human_verdict", "human_note"]
GUIDE = """# 판정 방법 (Phase 18 근거 검증)

`human_judging_sheet.csv`의 `판정(1·2·3)` 칸에 항목마다 숫자 하나를 적습니다.
왼쪽의 `판정할 문장`이 오른쪽 `관련 청크 부분`(사업보고서 발췌)에 근거가 있는지만 봅니다.

- `1` 모두 지지: 문장이 말하는 사실이 청크에 모두 있다(쉬운 말로 바꾼 표현·정확한 환산은 허용).
- `2` 일부만 지지: 일부만 청크에 있다(나열 중 일부만, 조건 일부만, 청크에 없는 원인·전망·일반론이
  덧붙음, 범위가 넓어짐, 주체가 다름).
- `3` 지지 안 됨: 청크에서 찾을 수 없거나 청크와 반대다.

제공된 청크만 근거로 삼고 아는 정보로 보충하지 않습니다. 애매하면 `메모`에 한 줄로 적어 주세요.
이 시트에는 검증 전후 정보도 judge 판정도 없고, 순서는 섞여 있습니다.
"""


def _chunks_text(chunk_ids: Sequence[str], chunks: Mapping[str, RetrievedChunk]) -> str:
    return "\n\n".join(
        f"[{cid}] ({chunks[cid].location})\n{chunks[cid].text.strip()}"
        for cid in chunk_ids
        if cid in chunks
    )


def _write_csv(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def write_sheets(
    selected: Sequence[tuple[int, str]],
    runs: Sequence[Sequence[Mapping[str, Any]]],
    chunks: Mapping[str, RetrievedChunk],
    *,
    raw_dir: Path,
    ids_path: Path,
) -> dict[str, Path]:
    """판정용 시트(`raw_dir`)와 ID만 남긴 커밋용 시트(`ids_path`), 선정 기록을 쓴다."""
    by_key = {(r, str(i["item_id"])): i for r, items in enumerate(runs) for i in items}
    judge_rows: list[dict[str, str]] = []
    id_rows: list[dict[str, str]] = []
    for n, (run, item_id) in enumerate(selected, start=1):
        item = by_key[(run, item_id)]
        sheet_id = f"s{n:02d}"
        sentence = f"{item['a_title']}\n{item['b_description']}"
        judge_rows.append(
            {
                "번호": sheet_id,
                "판정할 문장": sentence,
                "관련 청크 부분": _chunks_text(list(item["chunk_ids"]), chunks),
                "판정(1·2·3)": "",
                "메모": "",
            }
        )
        id_rows.append(
            {
                "sheet_id": sheet_id,
                "run": str(run),
                "item_id": item_id,
                "human_verdict": "",
                "human_note": "",
            }
        )
    judging = raw_dir / "human_judging_sheet.csv"
    _write_csv(judging, JUDGE_COLUMNS, judge_rows)
    _write_csv(ids_path, ID_COLUMNS, id_rows)
    guide = raw_dir / "human_judging_guide.md"
    guide.write_text(GUIDE, encoding="utf-8")
    record = raw_dir / "selection_record.json"
    record.write_text(
        json.dumps(
            {
                "seed": SAMPLE_SEED,
                "max_items": MAX_SAMPLE,
                "selected_in_sheet_order": [list(k) for k in selected],
                "changed": sum(by_key[k]["action"] == "trimmed" for k in selected),
                "unchanged": sum(by_key[k]["action"] != "trimmed" for k in selected),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return {"judging": judging, "ids": ids_path, "guide": guide, "record": record}
