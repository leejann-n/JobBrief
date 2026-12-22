"""E4 judge 반복에서 판정이 뒤집힌 항목의 사람 판정 시트(Phase 14 사전 등록 D).

- 뒤집힌 항목: 같은 생성 결과를 judge가 여러 번 채점했을 때, 항목 단위 strict 라벨
  (supported 대 그 외)이 pass마다 같지 않은 항목. judge 오류(판정 없음)가 있는 항목은 뺀다.
- 30개를 넘으면 시드 20261222로 30개를 뽑고, 순서는 같은 시드로 섞는다(원래 순서를 숨긴다).
- 판정용 시트: 항목 제목·설명과 인용 청크 **전문**만 있고 judge 판정·메모는 없다.
  이 파일은 사업보고서 원문을 담으므로 git 제외 폴더(`data/processed/phase14_raw/`)에만 둔다.
- 커밋용 시트: 같은 행의 ID(항목·청크)만 있고 본문·AI 문장은 없다. 사람이 채운 판정을 나중에
  `sheet_id`/`item_id`로 합친다.
"""

from __future__ import annotations

import csv
import json
import random
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from jobbrief.schemas.report import RetrievedChunk

SEED = 20261222
MAX_ITEMS = 30
JUDGE_COLUMNS = [
    "sheet_id",
    "corp_name",
    "kind",
    "title",
    "description",
    "cited_chunks",
    "human_verdict",
    "human_note",
]
ID_COLUMNS = [
    "sheet_id",
    "item_id",
    "corp_name",
    "kind",
    "chunk_ids",
    "human_verdict",
    "human_note",
]
KIND_LABEL = {"risk": "리스크", "business_direction": "사업 방향"}
INSTRUCTIONS = """# 판정 방법 (E4 뒤집힌 항목)

시트: `human_judging_sheet.csv`의 `human_verdict` 칸에 항목마다 하나를 적습니다.
- `supported`: 항목의 제목·설명이 말하는 사실이 인용 청크에 모두 있다(쉬운 말로 바꾼 표현은 허용).
- `partially_supported`: 일부만 청크에 있다(나열 중 일부만, 조건 일부만,
  청크에 없는 원인·전망이 덧붙음).
- `unsupported`: 청크에서 찾을 수 없거나 청크와 반대다.

기준은 기존 judge와 같습니다: 제공된 청크만 근거로 삼고 아는 정보로 보충하지 않으며, 숫자는
단위 환산·반올림이 정확할 때만 허용합니다. 애매하면 `human_note`에 한 줄로 이유를 적어 주세요.
이 시트에는 judge의 판정이 없습니다. 순서는 섞여 있습니다.
"""


def strict_label(record: Mapping[str, Any]) -> bool | None:
    """항목 단위 strict 라벨: supported면 True, 그 외 판정이면 False, judge 오류면 None."""
    verdict = record.get("verdict")
    return None if verdict is None else verdict == "supported"


def find_flipped(passes: Sequence[Sequence[Mapping[str, Any]]]) -> dict[str, Any]:
    """pass별 항목 기록에서 strict 라벨이 일치하지 않는 항목을 찾는다.

    반환: population(공통 항목 수), judged(모든 pass에서 판정이 있는 항목 수), flipped(항목 ID 목록,
    정렬), excluded_errors(어느 pass에서 judge 오류라 뺀 항목 ID).
    """
    if len(passes) < 2:
        raise ValueError("pass가 2개 이상 필요합니다")
    maps = [{str(r["item_id"]): r for r in p} for p in passes]
    common = sorted(set.intersection(*(set(m) for m in maps)))
    if any(set(m) != set(common) for m in maps):
        raise ValueError("pass마다 항목 ID 집합이 다릅니다(같은 생성 결과의 채점이어야 합니다)")
    flipped: list[str] = []
    errors: list[str] = []
    for item_id in common:
        labels = [strict_label(m[item_id]) for m in maps]
        if any(label is None for label in labels):
            errors.append(item_id)
        elif len(set(labels)) > 1:
            flipped.append(item_id)
    return {
        "population": len(common),
        "judged": len(common) - len(errors),
        "flipped": flipped,
        "excluded_errors": errors,
    }


def select_items(
    flipped: Sequence[str], *, max_items: int = MAX_ITEMS, seed: int = SEED
) -> list[str]:
    """뒤집힌 항목을 시드로 섞어 앞에서 `max_items`개(30 초과 시 추출, 이하여도 순서는 섞는다)."""
    ordered = sorted(flipped)
    random.Random(seed).shuffle(ordered)
    return ordered[:max_items]


def _chunks_text(chunk_ids: Sequence[str], chunks: Mapping[str, RetrievedChunk]) -> str:
    """judge가 본 형식 그대로 `[chunk_id] (섹션 경로) 본문`을 빈 줄로 이어 붙인다."""
    parts = [
        f"[{cid}] ({chunks[cid].location}) {chunks[cid].text.strip()}"
        for cid in chunk_ids
        if cid in chunks
    ]
    return "\n\n".join(parts)


def _write_csv(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def write_sheets(
    selected: Sequence[str],
    records: Mapping[str, Mapping[str, Any]],
    chunks: Mapping[str, RetrievedChunk],
    *,
    raw_dir: Path,
    ids_path: Path,
) -> dict[str, Path]:
    """판정용 시트(원문 포함, `raw_dir`)와 ID만 남긴 커밋용 시트(`ids_path`)를 쓴다."""
    judge_rows: list[dict[str, str]] = []
    id_rows: list[dict[str, str]] = []
    for i, item_id in enumerate(selected, start=1):
        rec = records[item_id]
        sheet_id = f"h{i:02d}"
        kind = KIND_LABEL.get(str(rec["kind"]), str(rec["kind"]))
        judge_rows.append(
            {
                "sheet_id": sheet_id,
                "corp_name": str(rec["corp_name"]),
                "kind": kind,
                "title": str(rec["title"]),
                "description": str(rec["description"]),
                "cited_chunks": _chunks_text(list(rec["chunk_ids"]), chunks),
                "human_verdict": "",
                "human_note": "",
            }
        )
        id_rows.append(
            {
                "sheet_id": sheet_id,
                "item_id": item_id,
                "corp_name": str(rec["corp_name"]),
                "kind": kind,
                "chunk_ids": ";".join(rec["chunk_ids"]),
                "human_verdict": "",
                "human_note": "",
            }
        )
    judging = raw_dir / "human_judging_sheet.csv"
    _write_csv(judging, JUDGE_COLUMNS, judge_rows)
    _write_csv(ids_path, ID_COLUMNS, id_rows)
    guide = raw_dir / "human_judging_guide.md"
    guide.write_text(INSTRUCTIONS, encoding="utf-8")
    return {"judging": judging, "ids": ids_path, "guide": guide}


def write_selection_record(
    path: Path, info: Mapping[str, Any], selected: Sequence[str], *, max_items: int, seed: int
) -> None:
    """어떤 항목이 왜 뽑혔는지의 기록(비공개 폴더). 시트의 `sheet_id`는 이 순서의 번호다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "seed": seed,
        "max_items": max_items,
        "population": info["population"],
        "judged_in_all_passes": info["judged"],
        "flipped_total": len(info["flipped"]),
        "excluded_errors": info["excluded_errors"],
        "selected_in_sheet_order": list(selected),
        "truncated": len(info["flipped"]) > max_items,
    }
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
