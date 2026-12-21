"""`prompts/` 폴더의 마크다운 프롬프트를 로드하고 `{{var}}`를 치환한다."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROMPTS_DIR = Path(__file__).resolve().parents[3] / "prompts"

_VAR_RE = re.compile(r"\{\{(\w+)\}\}")
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*\r?\n?", re.DOTALL)
_SYSTEM_RE = re.compile(r"^# System[ \t]*$", re.MULTILINE)
_USER_RE = re.compile(r"^# User[ \t]*$", re.MULTILINE)


class PromptError(Exception):
    """프롬프트 형식 오류 또는 변수 불일치."""


@dataclass(frozen=True)
class Prompt:
    """로드된 프롬프트: 시스템/사용자 본문과 프런트매터 메타데이터."""

    system: str
    user: str
    meta: dict[str, Any] = field(default_factory=dict)


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """맨 위 `---` 프런트매터를 (메타, 나머지 본문)으로 분리한다."""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    meta: dict[str, Any] = {}
    for line in match.group(1).splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        value = value.strip()
        meta[key.strip()] = int(value) if value.isdigit() else value
    return meta, text[match.end() :]


def _split_blocks(body: str, path: str) -> tuple[str, str]:
    """본문을 `# System` / `# User` 블록으로 나눈다. User는 없을 수 있다."""
    sys_m = _SYSTEM_RE.search(body)
    if not sys_m:
        raise PromptError(f"{path}: '# System' 블록이 없습니다")
    user_m = _USER_RE.search(body, sys_m.end())
    if user_m:
        return body[sys_m.end() : user_m.start()].strip(), body[user_m.end() :].strip()
    return body[sys_m.end() :].strip(), ""


def _substitute(text: str, variables: dict[str, Any]) -> str:
    """`{{name}}`만 치환한다. 단일 중괄호는 건드리지 않는다."""
    return _VAR_RE.sub(lambda m: str(variables[m.group(1)]), text)


def load_prompt(path: str, prompts_dir: Path | None = None, **variables: Any) -> Prompt:
    """`prompts/` 기준 상대 경로의 프롬프트를 로드해 변수를 치환한다.

    템플릿에 있는데 전달되지 않은 변수, 또는 전달됐지만 쓰이지 않은 변수가 있으면
    PromptError를 낸다.
    """
    root = prompts_dir or PROMPTS_DIR
    file = root / path
    if not file.is_file():
        raise PromptError(f"프롬프트 파일을 찾을 수 없습니다: {path}")
    text = file.read_text(encoding="utf-8-sig")
    meta, body = _parse_frontmatter(text)
    system, user = _split_blocks(body, path)

    used = set(_VAR_RE.findall(system)) | set(_VAR_RE.findall(user))
    missing = used - variables.keys()
    unused = variables.keys() - used
    if missing:
        raise PromptError(f"{path}: 누락된 변수 {sorted(missing)}")
    if unused:
        raise PromptError(f"{path}: 사용되지 않은 변수 {sorted(unused)}")

    return Prompt(
        system=_substitute(system, variables),
        user=_substitute(user, variables),
        meta=meta,
    )
