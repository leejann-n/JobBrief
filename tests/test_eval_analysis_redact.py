"""eval_analysis.redact: 70자 연속 일치 줄임·검사, 키 제거, 해시 기록."""

from __future__ import annotations

import json
from pathlib import Path

from jobbrief.eval_analysis import redact

# 가짜 "보고서 원문"(실제 사업보고서가 아니다)
REF = (
    "당사의 주요 원재료 가격은 국제 시장 상황에 따라 변동하며, 환율 변동은 매출과 이익에 "
    "직접적인 영향을 미칠 수 있습니다. 회사는 환위험을 줄이기 위해 파생상품을 활용하고 있습니다. "
    "또한 해외 생산 법인의 현지 통화 표시 자산과 부채는 결산 시점의 환율로 환산되어 재무제표에 "
    "반영되며, 이 과정에서 발생하는 환산손익은 자본 항목으로 처리됩니다."
)
GRAMS = redact.build_gram_index([REF])


def _run(text: str, n: int, start: int = 0) -> str:
    return redact.normalize_ws(text)[start : start + n]


def test_short_overlap_is_kept() -> None:
    text = "가격 변동은 " + _run(REF, 70) + " 라고 한다"  # 정확히 70자 일치: 허용
    out, n = redact.shorten_long_matches(text, GRAMS)
    assert n == 0 and out == text
    assert not redact.longest_match_exceeds(text, GRAMS)


def test_71_chars_is_shortened_to_70_plus_ellipsis() -> None:
    quoted = _run(REF, 71)
    out, n = redact.shorten_long_matches('회사는 "' + quoted + '"라고 밝혔다.', GRAMS)
    assert n == 1
    assert quoted[:70] + redact.ELLIPSIS in out
    assert quoted not in out
    assert not redact.longest_match_exceeds(out, GRAMS)


def test_long_quote_cut_and_surrounding_text_kept() -> None:
    quoted = _run(REF, 120, 5)
    out, n = redact.shorten_long_matches(f"앞 문장. {quoted} 뒤 문장.", GRAMS)
    assert n == 1 and out.startswith("앞 문장. ") and out.endswith("… 뒤 문장.")
    assert quoted[:70] in out and quoted[:71] not in out


def test_whitespace_differences_still_match() -> None:
    quoted = _run(REF, 100).replace(" ", "\n  ")
    assert redact.longest_match_exceeds(quoted, GRAMS)


def test_separate_matches_are_each_shortened() -> None:
    a, b = _run(REF, 90, 0), _run(REF, 90, 60)
    out, n = redact.shorten_long_matches(f"{a} 그리고 직접 쓴 문장입니다 {b}", GRAMS)
    assert n == 2 and not redact.longest_match_exceeds(out, GRAMS)


def test_redact_json_and_strip_keys() -> None:
    quoted = _run(REF, 100)
    obj = {
        "items": [{"title": "환율", "description": quoted, "n": 3}],
        "chunk_text": REF,
        "nested": {"chunk_text": REF, "ok": "짧은 말"},
    }
    stripped, ks = redact.strip_keys(obj, ["chunk_text"])
    assert ks == 2 and "chunk_text" not in stripped and "chunk_text" not in stripped["nested"]
    out, n = redact.redact_json(stripped, GRAMS)
    assert n == 1 and out["items"][0]["n"] == 3 and out["nested"]["ok"] == "짧은 말"
    assert redact.check_committable(out, GRAMS) == []
    assert obj["items"][0]["description"] == quoted  # 원본은 건드리지 않는다


def test_check_committable_flags_long_match_and_snippet() -> None:
    bad = {"a": {"desc": _run(REF, 80)}, "citations": [{"snippet": "x" * 201}]}
    problems = redact.check_committable(bad, GRAMS)
    assert any("$.a.desc" in p and "70자" in p for p in problems)
    assert any("snippet 201자" in p for p in problems)
    assert redact.check_committable({"snippet": "x" * 200, "t": "무관한 문장"}, GRAMS) == []


def test_hash_and_size_ignore_crlf_vs_lf(tmp_path: Path) -> None:
    """Windows(CRLF) 작업 폴더와 Linux(LF) 체크아웃에서 해시·크기가 같아야 CI가 안 깨진다."""
    lf, crlf = tmp_path / "lf.json", tmp_path / "crlf.json"
    lf.write_bytes(b'{\n  "a": 1\n}\n')
    crlf.write_bytes(b'{\r\n  "a": 1\r\n}\r\n')
    assert redact.file_sha256(lf) == redact.file_sha256(crlf)
    assert redact.file_size(lf) == redact.file_size(crlf) == 13


def test_redaction_record_hashes(tmp_path: Path) -> None:
    raw, out = tmp_path / "raw.json", tmp_path / "out.json"
    raw.write_text(json.dumps({"t": REF}, ensure_ascii=False), encoding="utf-8")
    out.write_text(json.dumps({"t": "…"}, ensure_ascii=False), encoding="utf-8")
    rec = redact.redaction_record([(raw, out)], shortened=1, stripped=0)
    f = rec["files"][0]
    assert f["name"] == "out.json" and f["raw_sha256"] != f["committed_sha256"]
    assert len(f["raw_sha256"]) == 64 and "raw.json" not in json.dumps(
        rec
    )  # 원본 경로는 남기지 않음
    assert rec["limit_chars"] == 70 and rec["snippet_max_chars"] == 200
