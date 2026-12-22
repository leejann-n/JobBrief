"""결과·시트 파일에 발췌 규칙(redact.py)을 적용하는 파일 단위 함수.

JSON(.json), JSON Lines(.jsonl), CSV(.csv)를 읽는다. 원본은 고치지 않고 새 파일에 쓴다.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from jobbrief.eval_analysis import redact

SUFFIXES = {".json", ".jsonl", ".csv"}


def iter_files(paths: Iterable[Path]) -> list[Path]:
    """파일·폴더 목록을 검사 대상 파일(.json/.jsonl/.csv) 목록으로 펼친다(폴더는 재귀)."""
    out: list[Path] = []
    for p in paths:
        if p.is_dir():
            out += sorted(f for f in p.rglob("*") if f.suffix.lower() in SUFFIXES and f.is_file())
        elif p.suffix.lower() in SUFFIXES:
            out.append(p)
        else:
            raise ValueError(f"지원하지 않는 파일 형식입니다: {p.name}")
    return out


def load_obj(path: Path) -> Any:
    """파일을 JSON 비슷한 객체로 읽는다(JSONL은 줄 목록, CSV는 행 딕셔너리 목록)."""
    suffix = path.suffix.lower()
    if suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8"))
    if suffix == ".jsonl":
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    if suffix == ".csv":
        with path.open(newline="", encoding="utf-8-sig") as fh:
            return list(csv.DictReader(fh))
    raise ValueError(f"지원하지 않는 파일 형식입니다: {path.name}")


def check_files(
    paths: Sequence[Path], grams: set[str], *, check_quotes: bool = True
) -> dict[str, list[str]]:
    """파일별 커밋 전 검사 결과(문제가 있는 파일만, 키는 파일 이름)."""
    problems: dict[str, list[str]] = {}
    for path in iter_files(paths):
        found = redact.check_committable(load_obj(path), grams, check_quotes=check_quotes)
        if found:
            problems[path.name] = found
    return problems


def convert_json_files(
    raw_paths: Sequence[Path],
    out_dir: Path,
    grams: set[str],
    *,
    strip: Sequence[str] = (),
    record_name: str,
) -> dict[str, Any]:
    """JSON 결과 파일을 변환해 `out_dir`에 쓴다(청크 본문 키 제거 → 70자 초과 일치 줄임).

    변환본이 커밋 전 검사를 통과하지 못하면 아무것도 쓰지 않고 ValueError를 낸다.
    이미 있는 파일은 덮어쓰지 않는다. 변환 전후 해시 기록을 `{record_name}_redaction.json`에 쓴다.
    """
    converted: list[tuple[Path, Path, Any]] = []
    shortened = stripped = 0
    for raw in raw_paths:
        if raw.suffix.lower() != ".json":
            raise ValueError(f"변환은 .json만 지원합니다: {raw.name}")
        target = out_dir / raw.name
        if target.exists():
            raise FileExistsError(f"이미 있는 파일은 덮어쓰지 않습니다: {target.name}")
        obj, n_strip = redact.strip_keys(load_obj(raw), strip)
        obj, n_short = redact.redact_json(obj, grams)
        shortened, stripped = shortened + n_short, stripped + n_strip
        if problems := redact.check_committable(obj, grams):
            raise ValueError(f"{raw.name}: 변환 후에도 검사 실패: {problems[:3]}")
        converted.append((raw, target, obj))
    record_path = out_dir / f"{record_name}_redaction.json"
    if record_path.exists():
        raise FileExistsError(f"이미 있는 파일은 덮어쓰지 않습니다: {record_path.name}")
    out_dir.mkdir(parents=True, exist_ok=True)
    for _, target, obj in converted:
        _write_lf(target, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
    record = redact.redaction_record(
        [(raw, target) for raw, target, _ in converted], shortened=shortened, stripped=stripped
    )
    _write_lf(record_path, json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    return record


def _write_lf(path: Path, text: str) -> None:
    """줄바꿈을 LF로 쓴다(Windows의 write_text는 CRLF로 바꿔 저장소 형식과 달라진다)."""
    path.write_bytes(text.encode("utf-8"))
