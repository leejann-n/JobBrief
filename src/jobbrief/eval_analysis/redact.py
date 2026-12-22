"""공개 저장소 발췌 규칙(EVALUATION.md "Phase 14 사전 등록" A)의 기계적 변환·검사.

- 청크 본문 키 제거, AI 텍스트 안 보고서 원문과의 연속 일치 70자 초과분 "…"로 줄임,
  변환 전후 SHA-256 기록, 커밋 전 검사(70자 연속 일치 + 200자 snippet).
- 보고서 원문(청크)은 호출자가 `refs`로 준다. 이 모듈은 파일·DB를 직접 읽지 않는다(해시 제외).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from jobbrief.demo_data import find_snippets
from jobbrief.schemas.report import SNIPPET_MAX

QUOTE_LIMIT = 70  # 평가 결과 파일의 AI 인용 상한(연속 일치 글자 수)
ELLIPSIS = "…"
_WS = re.compile(r"\s+")


def normalize_ws(text: str) -> str:
    """연속 공백(줄바꿈 포함)을 공백 하나로 줄이고 앞뒤를 자른다."""
    return _WS.sub(" ", text).strip()


def build_gram_index(refs: Iterable[str], limit: int = QUOTE_LIMIT) -> set[str]:
    """원문들에서 (limit+1)글자 조각을 모두 모은다. 이 집합에 든 조각이 있으면 초과 일치다."""
    size = limit + 1
    grams: set[str] = set()
    for ref in refs:
        norm = normalize_ws(ref)
        grams.update(norm[i : i + size] for i in range(len(norm) - size + 1))
    return grams


def _spans(norm: str, grams: set[str], limit: int) -> list[tuple[int, int]]:
    """정규화된 텍스트에서 원문과 limit자 넘게 이어서 일치하는 구간(합쳐서) 목록."""
    size = limit + 1
    spans: list[tuple[int, int]] = []
    for i in range(len(norm) - size + 1):
        if norm[i : i + size] in grams:
            start, end = i, i + size
            if spans and start <= spans[-1][1]:
                spans[-1] = (spans[-1][0], max(spans[-1][1], end))
            else:
                spans.append((start, end))
    return spans


def longest_match_exceeds(text: str, grams: set[str], limit: int = QUOTE_LIMIT) -> bool:
    """텍스트가 원문과 limit자를 넘게 연속 일치하는 곳이 있는지."""
    return bool(_spans(normalize_ws(text), grams, limit))


def shorten_long_matches(text: str, grams: set[str], limit: int = QUOTE_LIMIT) -> tuple[str, int]:
    """원문과 limit자 넘게 일치하는 구간은 앞 limit자만 남기고 "…"로 줄인다.

    일치가 없으면 원문 텍스트를 그대로(공백 정규화도 하지 않고) 돌려준다. 일치가 없어질 때까지
    반복한다. 반환: (결과 텍스트, 줄인 구간 수).
    """
    norm = normalize_ws(text)
    total = 0
    while spans := _spans(norm, grams, limit):
        pieces: list[str] = []
        cursor = 0
        for start, end in spans:
            pieces.append(norm[cursor:start])
            pieces.append(norm[start : start + limit] + ELLIPSIS)
            cursor = end
        pieces.append(norm[cursor:])
        norm = "".join(pieces)
        total += len(spans)
    return (norm, total) if total else (text, 0)


def redact_json(obj: Any, grams: set[str], limit: int = QUOTE_LIMIT) -> tuple[Any, int]:
    """JSON 값 안의 모든 문자열에 `shorten_long_matches`를 적용한 복사본과 줄인 구간 수."""
    if isinstance(obj, str):
        return shorten_long_matches(obj, grams, limit)
    if isinstance(obj, list):
        pairs = [redact_json(v, grams, limit) for v in obj]
        return [p[0] for p in pairs], sum(p[1] for p in pairs)
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        count = 0
        for key, value in obj.items():
            out[key], n = redact_json(value, grams, limit)
            count += n
        return out, count
    return obj, 0


def strip_keys(obj: Any, keys: Iterable[str]) -> tuple[Any, int]:
    """지정한 이름의 키(예: 청크 본문)를 모든 깊이에서 뺀 복사본과 뺀 개수."""
    drop = set(keys)
    if isinstance(obj, list):
        pairs = [strip_keys(v, drop) for v in obj]
        return [p[0] for p in pairs], sum(p[1] for p in pairs)
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        count = 0
        for key, value in obj.items():
            if key in drop:
                count += 1
                continue
            out[key], n = strip_keys(value, drop)
            count += n
        return out, count
    return obj, 0


def _strings(obj: Any, path: str = "$") -> list[tuple[str, str]]:
    if isinstance(obj, str):
        return [(path, obj)]
    if isinstance(obj, list):
        return [s for i, v in enumerate(obj) for s in _strings(v, f"{path}[{i}]")]
    if isinstance(obj, Mapping):
        return [s for k, v in obj.items() for s in _strings(v, f"{path}.{k}")]
    return []


def check_committable(
    obj: Any,
    grams: set[str],
    *,
    limit: int = QUOTE_LIMIT,
    snippet_max: int = SNIPPET_MAX,
    check_quotes: bool = True,
) -> list[str]:
    """커밋 전 검사. 문제 목록(없으면 빈 목록): 원문과 limit자 초과 연속 일치, snippet 길이 초과.

    `check_quotes=False`는 평가 고정 입력(발췌 조각당 200자 허용)용으로 snippet 길이만 본다.
    """
    problems = (
        [
            f"{path}: 보고서 원문과 {limit}자 넘게 연속 일치"
            for path, text in _strings(obj)
            if longest_match_exceeds(text, grams, limit)
        ]
        if check_quotes
        else []
    )
    problems += [
        f"snippet {len(s)}자 (조각당 {snippet_max}자 이하여야 함)"
        for s in find_snippets(obj)
        if len(s) > snippet_max
    ]
    return problems


def normalized_bytes(path: Path) -> bytes:
    """파일 내용에서 줄바꿈 CRLF를 LF로 바꾼 바이트. 저장소는 LF로 보관하지만 Windows 작업 폴더는
    CRLF일 수 있어, 해시·크기는 이 정규화 후 값으로 재야 어느 OS에서도 같다."""
    return path.read_bytes().replace(b"\r\n", b"\n")


def file_sha256(path: Path) -> str:
    """줄바꿈을 LF로 정규화한 내용의 SHA-256(16진수)."""
    return hashlib.sha256(normalized_bytes(path)).hexdigest()


def file_size(path: Path) -> int:
    """줄바꿈을 LF로 정규화한 내용의 바이트 수."""
    return len(normalized_bytes(path))


def redaction_record(
    pairs: Sequence[tuple[Path, Path]], *, shortened: int, stripped: int
) -> dict[str, Any]:
    """변환 전후 파일 해시 기록(원본 경로는 폴더 이름만 남긴다). pairs = (원본, 변환본)."""
    return {
        "files": [
            {
                "name": out.name,
                "raw_sha256": file_sha256(raw),
                "committed_sha256": file_sha256(out),
            }
            for raw, out in pairs
        ],
        "shortened_spans": shortened,
        "stripped_keys": stripped,
        "limit_chars": QUOTE_LIMIT,
        "snippet_max_chars": SNIPPET_MAX,
    }
