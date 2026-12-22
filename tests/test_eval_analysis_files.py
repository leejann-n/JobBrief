"""eval_analysis.files: 파일 단위 검사·변환(덮어쓰기 금지, 원본 보존, 해시 기록)."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from jobbrief.eval_analysis import files, redact

REF = (
    "당사는 반도체 사업에서 공정 미세화와 고대역폭 메모리 확대를 통해 경쟁력을 높이고 있으며, "
    "이를 위해 연구개발 투자와 설비 투자를 지속적으로 확대하고 있습니다. 또한 고객사와의 협력을 "
    "강화하여 안정적인 공급망을 구축하고 있습니다."
)
GRAMS = redact.build_gram_index([REF])
LONG = redact.normalize_ws(REF)[:100]


def _write_json(path: Path, obj: object) -> Path:
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return path


def test_check_files_json_jsonl_csv(tmp_path: Path) -> None:
    bad_json = _write_json(tmp_path / "bad.json", {"items": [{"description": LONG}]})
    good_json = _write_json(tmp_path / "good.json", {"items": [{"description": "짧은 설명"}]})
    jl = tmp_path / "q.jsonl"
    jl.write_text(json.dumps({"q": LONG}, ensure_ascii=False) + "\n", encoding="utf-8")
    sheet = tmp_path / "sheet.csv"
    with sheet.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=["item_id", "cited_chunks"])
        w.writeheader()
        w.writerow({"item_id": "a:1", "cited_chunks": LONG})
    problems = files.check_files([tmp_path], GRAMS)
    assert set(problems) == {bad_json.name, jl.name, sheet.name}
    assert good_json.name not in problems


def test_fixed_input_mode_skips_quote_check_but_keeps_snippet_limit(tmp_path: Path) -> None:
    """평가 고정 입력은 발췌 200자까지 허용: 70자 검사는 끄고 snippet 200자 검사는 유지한다."""
    ok = _write_json(tmp_path / "ok.json", {"citations": [{"snippet": LONG}]})
    too_long = _write_json(tmp_path / "long.json", {"citations": [{"snippet": "가" * 201}]})
    assert files.check_files([ok], GRAMS) != {}
    assert files.check_files([ok], GRAMS, check_quotes=False) == {}
    assert set(files.check_files([ok, too_long], GRAMS, check_quotes=False)) == {too_long.name}


def test_iter_files_rejects_unknown_suffix(tmp_path: Path) -> None:
    other = tmp_path / "x.txt"
    other.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError):
        files.iter_files([other])


def test_convert_writes_copies_record_and_keeps_raw(tmp_path: Path) -> None:
    raw_dir, out_dir = tmp_path / "raw", tmp_path / "out"
    raw_dir.mkdir()
    raw = _write_json(
        raw_dir / "run1.json",
        {"items": [{"id": "a", "description": LONG, "chunk_text": REF}], "n": 1},
    )
    before = raw.read_bytes()
    record = files.convert_json_files([raw], out_dir, GRAMS, strip=["chunk_text"], record_name="t")
    assert raw.read_bytes() == before  # 원본 그대로
    out = json.loads((out_dir / "run1.json").read_text(encoding="utf-8"))
    assert "chunk_text" not in out["items"][0] and out["items"][0]["description"].endswith("…")
    assert files.check_files([out_dir / "run1.json"], GRAMS) == {}
    assert record["shortened_spans"] == 1 and record["stripped_keys"] == 1
    saved = json.loads((out_dir / "t_redaction.json").read_text(encoding="utf-8"))
    assert saved["files"][0]["raw_sha256"] != saved["files"][0]["committed_sha256"]


def test_convert_refuses_overwrite_and_leaves_no_partial_files(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    a = _write_json(tmp_path / "a.json", {"t": "무관"})
    b = _write_json(tmp_path / "b.json", {"t": "무관"})
    (out_dir / "b.json").write_text("{}", encoding="utf-8")  # 둘째가 이미 있음
    with pytest.raises(FileExistsError):
        files.convert_json_files([a, b], out_dir, GRAMS, record_name="t")
    assert not (out_dir / "a.json").exists()  # 먼저 전부 검사하고 쓰므로 일부만 쓰이지 않는다
    assert not (out_dir / "t_redaction.json").exists()


def test_convert_rejects_non_json(tmp_path: Path) -> None:
    csv_file = tmp_path / "s.csv"
    csv_file.write_text("a\n1\n", encoding="utf-8")
    with pytest.raises(ValueError):
        files.convert_json_files([csv_file], tmp_path / "o", GRAMS, record_name="t")
