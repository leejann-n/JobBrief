"""표시할 글의 경험 ID(exp-02)를 경험 제목으로 바꾼다. 화면과 마크다운이 같이 쓴다.

저장 파일의 값은 그대로 두고, 그릴 때만 바꾼다(ID로 경험을 찾는 칸은 건드리지 않는다).
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping, Sequence
from typing import Any, TypeVar

from pydantic import BaseModel

from jobbrief.schemas.experience import Experience

DELETED = "삭제된 경험"
# ID로 쓰는 칸(값을 바꾸면 경험을 못 찾는다)과 사용자가 쓴 원문 칸
KEEP_FIELDS = {
    "experience_id",
    "experience_ids",
    "evidence_experience_ids",
    "source_excerpt",
    "original",
}
# (받침 있을 때, 없을 때)
_PARTICLES = (("은", "는"), ("이", "가"), ("을", "를"), ("과", "와"), ("으로", "로"))
_ALL = "|".join(sorted({p for pair in _PARTICLES for p in pair}, key=len, reverse=True))
# 조사 뒤가 한글이면 조사가 아닐 수 있다("exp-02이고"). "와의"·"로의"만 예외
_ID_RE = re.compile(rf"(?<![A-Za-z])(exp-\d+)(?:({_ALL})(?=의|[^가-힣]|$))?")
_RIEUL = 8  # 종성 ㄹ: "로"를 쓴다

T = TypeVar("T")


def experience_titles(experiences: Sequence[Experience]) -> dict[str, str]:
    """경험 ID → 제목."""
    return {e.id: e.title for e in experiences}


def _final_consonant(title: str) -> int | None:
    """제목 마지막 글자의 종성 번호(0은 받침 없음). 한글로 끝나지 않으면 None."""
    last = next((ch for ch in reversed(title) if ch.isalnum()), "")
    return (ord(last) - 0xAC00) % 28 if "가" <= last <= "힣" else None


def _particle(particle: str, title: str) -> str:
    final = _final_consonant(title)
    pair = next((p for p in _PARTICLES if particle in p), None)
    if pair is None or final is None:
        return particle
    closed = final != 0 and not (pair[0] == "으로" and final == _RIEUL)
    return pair[0] if closed else pair[1]


def name_experiences(text: str, titles: Mapping[str, str]) -> str:
    """글 속 경험 ID를 「제목」으로 바꾸고 뒤따르는 조사를 제목에 맞춘다."""

    def repl(m: re.Match[str]) -> str:
        title = titles.get(m.group(1))
        name = f"「{title}」" if title else DELETED
        return name + (_particle(m.group(2), title or DELETED) if m.group(2) else "")

    return _ID_RE.sub(repl, text)


def with_experience_titles(value: T, titles: Mapping[str, str]) -> T:
    """모델·목록 안의 모든 표시 글에 `name_experiences`를 적용한 사본(바뀐 칸만 새로 만든다)."""
    if isinstance(value, str):
        return name_experiences(value, titles)  # type: ignore[return-value]
    if isinstance(value, list):
        return [with_experience_titles(v, titles) for v in value]  # type: ignore[return-value]
    if isinstance(value, dict):
        return {k: with_experience_titles(v, titles) for k, v in value.items()}  # type: ignore
    if isinstance(value, BaseModel):
        names: Sequence[str] = list(type(value).model_fields)
    elif dataclasses.is_dataclass(value):
        names = [f.name for f in dataclasses.fields(value)]
    else:
        return value
    changed: dict[str, Any] = {}
    for name in names:
        old = getattr(value, name)
        if name in KEEP_FIELDS:
            continue
        new = with_experience_titles(old, titles)
        if new != old:
            changed[name] = new
    if not changed:
        return value
    if isinstance(value, BaseModel):
        return value.model_copy(update=changed)  # type: ignore[return-value]
    return dataclasses.replace(value, **changed)  # type: ignore[type-var]
