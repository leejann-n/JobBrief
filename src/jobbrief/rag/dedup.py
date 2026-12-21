"""검색 결과 중복 제거: 본문이 거의 같은 청크는 점수가 높은 것만 남긴다.

같은 문단이 II(위험관리)와 IV(경영진단)에 반복되거나 청크 경계만 다르게 잘린 경우를 걸러낸다.
유사도는 임베딩 모델과 무관하게 본문 텍스트로 계산한다(단어 3-gram 겹침 계수).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from jobbrief.schemas.report import RetrievedChunk

DEFAULT_THRESHOLD = 0.8
SHINGLE_SIZE = 3
_TOKEN_RE = re.compile(r"\w+")


def shingles(text: str) -> frozenset[tuple[str, ...]]:
    """텍스트의 단어 3-gram 집합. 단어가 3개 미만이면 전체를 하나로 본다."""
    tokens = _TOKEN_RE.findall(text.lower())
    if len(tokens) < SHINGLE_SIZE:
        return frozenset([tuple(tokens)]) if tokens else frozenset()
    return frozenset(
        tuple(tokens[i : i + SHINGLE_SIZE]) for i in range(len(tokens) - SHINGLE_SIZE + 1)
    )


def text_similarity(a: frozenset[tuple[str, ...]], b: frozenset[tuple[str, ...]]) -> float:
    """겹침 계수 |A∩B| / min(|A|,|B|). 한 청크가 다른 청크에 포함되어도 1.0에 가깝다."""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def dedup_chunks(
    chunks: Sequence[RetrievedChunk], threshold: float = DEFAULT_THRESHOLD
) -> list[RetrievedChunk]:
    """점수 높은 순으로 훑으며, 이미 남긴 청크와 본문이 threshold 이상 겹치면 버린다.

    같은 chunk_id는 하나만 남긴다. 결과는 점수 내림차순이다.
    """
    kept: list[RetrievedChunk] = []
    kept_shingles: list[frozenset[tuple[str, ...]]] = []
    for chunk in sorted(chunks, key=lambda c: (-c.score, c.chunk_id)):
        if any(chunk.chunk_id == k.chunk_id for k in kept):
            continue
        sh = shingles(chunk.text)
        if any(text_similarity(sh, other) >= threshold for other in kept_shingles):
            continue
        kept.append(chunk)
        kept_shingles.append(sh)
    return kept
