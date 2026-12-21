"""데모 데이터(`data/demo/`) 검사와 정리: 인용 길이, 위험 패턴, 스키마, 고아 파일.

`scripts/build_demo_data.py`(만들 때)와 `tests/test_demo_data.py`(커밋된 데이터)가 같이 쓴다.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from jobbrief.analysis.experience import ExperienceStore
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.documents import DocumentsResult, EssayReview
from jobbrief.schemas.interview import AnswerReview, InterviewResult
from jobbrief.schemas.report import SNIPPET_MAX

# 데모 데이터에 있으면 안 되는 흔적. 실명·홈 폴더 이름은 코드에 적지 않고 `extra_names`로 받는다
# (공개 저장소의 코드에 개인 이름이 남지 않게 한다).
RISK_PATTERNS: dict[str, re.Pattern[str]] = {
    "경로": re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/](?![\\/])|/Users/|/home/\w+"),
    "키": re.compile(
        r"sk-ant-[\w-]{8,}|sk-[A-Za-z0-9]{20,}|\b[A-Z_]*API[_-]?KEY\b\s*[:=]\s*\S{8,}",
        re.IGNORECASE,
    ),
    "이메일": re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    "전화번호": re.compile(r"(?<!\d)0\d{1,2}-\d{3,4}-\d{4}(?!\d)"),
    "네이버": re.compile(r"네이버|naver", re.IGNORECASE),
}
TEXT_SUFFIXES = {".json", ".md", ".txt"}


def _strings(obj: Any) -> Iterator[str]:
    """JSON 값 안의 모든 문자열(키는 제외)."""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for value in obj.values():
            yield from _strings(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _strings(value)


def _dicts(obj: Any) -> Iterator[dict[str, Any]]:
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _dicts(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _dicts(value)


def find_snippets(obj: Any) -> list[str]:
    """JSON 안의 모든 인용 조각(`snippet` 문자열)."""
    return [d["snippet"] for d in _dicts(obj) if isinstance(d.get("snippet"), str)]


def trim_snippet(text: str, limit: int = SNIPPET_MAX) -> str:
    """`limit`자 이하로, 가능하면 낱말(공백) 경계에서 자른다. 공백이 없으면 글자 수로 자른다."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    if not text[limit].isspace() and (cut := head.rfind(" ")) > 0:
        head = head[:cut]
    return head.rstrip()


def trim_snippets(obj: Any, limit: int = SNIPPET_MAX) -> int:
    """JSON 안의 긴 인용 조각을 제자리에서 자르고, 자른 개수를 돌려준다."""
    count = 0
    for d in _dicts(obj):
        text = d.get("snippet")
        if isinstance(text, str) and len(text) > limit:
            d["snippet"] = trim_snippet(text, limit)
            count += 1
    return count


def scan_risks(text: str, extra_names: Iterable[str] = ()) -> list[str]:
    """위험 패턴 종류 목록(없으면 빈 목록). `extra_names`는 글자 그대로 찾는다."""
    found = [kind for kind, pattern in RISK_PATTERNS.items() if pattern.search(text)]
    found += [f"이름:{name}" for name in extra_names if name and name in text]
    return found


def _validate(path: Path, model: type[BaseModel], root: Path, problems: list[str]) -> Any:
    """파일을 읽어 스키마를 검증한다. 읽은 JSON을 돌려주고, 실패하면 문제를 적고 None."""
    rel = path.relative_to(root).as_posix()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        model.model_validate(data)
    except (OSError, ValueError, ValidationError) as exc:
        problems.append(f"{rel}: 스키마 오류 ({type(exc).__name__})")
        return None
    return data


def _check_content(rel: str, data: Any, extra_names: Iterable[str], problems: list[str]) -> None:
    for snippet in find_snippets(data):
        if len(snippet) > SNIPPET_MAX:
            problems.append(
                f"{rel}: 인용 조각 {len(snippet)}자(조각당 {SNIPPET_MAX}자 이하여야 함)"
            )
    if any(d.get("source_type") == "news" for d in _dicts(data)):
        problems.append(f"{rel}: source_type이 news인 인용이 있습니다")
    if isinstance(data, dict) and (news := data.get("news")) and news.get("topics"):
        problems.append(f"{rel}: 뉴스에서 나온 주제(news.topics)가 있습니다")


def validate_demo_dir(root: Path, extra_names: Iterable[str] = ()) -> list[str]:
    """데모 폴더의 문제 목록(없으면 빈 목록)."""
    extra = list(extra_names)
    problems: list[str] = []
    brief_paths = sorted((root / "briefs").glob("*.json"))
    if not brief_paths:
        problems.append("briefs/에 브리프가 없습니다")
    ids = {p.stem for p in brief_paths}
    families: dict[str, list[tuple[str, type[BaseModel]]]] = {
        "briefs": [("", JobBrief)],
        "documents": [(".documents.json", DocumentsResult), (".review-", EssayReview)],
        "interview": [(".interview.json", InterviewResult), (".answer-", AnswerReview)],
    }
    parsed: dict[Path, Any] = {}
    for folder, kinds in families.items():
        for path in sorted((root / folder).glob("*.json")):
            rel = path.relative_to(root).as_posix()
            owner = path.name if folder == "briefs" else path.name.split(".", 1)[0]
            if owner.removesuffix(".json") not in ids:
                problems.append(f"{rel}: 브리프 {owner}가 없습니다(고아 파일)")
                continue
            model = next((m for key, m in kinds if key and key in path.name), None)
            model = model or (JobBrief if folder == "briefs" else None)
            if model is None:
                problems.append(f"{rel}: 알 수 없는 파일 종류")
                continue
            if (data := _validate(path, model, root, problems)) is not None:
                parsed[path] = data
                _check_content(rel, data, extra, problems)
    experiences = root / "experiences.json"
    if experiences.is_file():
        try:
            ExperienceStore(experiences).load()
        except (OSError, ValueError, ValidationError):
            problems.append("experiences.json: 스키마 오류")
    _check_answer_sets(root, parsed, problems)
    for path in sorted(p for p in root.rglob("*") if p.suffix in TEXT_SUFFIXES):
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        if path in parsed or path.suffix == ".json":
            try:
                text = "\n".join(_strings(json.loads(text)))  # 이스케이프를 푼 값으로 검사
            except ValueError:
                pass
        for kind in scan_risks(text, extra):
            problems.append(f"{rel}: 위험 패턴({kind})")
    return problems


def _check_answer_sets(root: Path, parsed: dict[Path, Any], problems: list[str]) -> None:
    """답변 피드백의 세트가 저장된 질문 세트와 같아야 화면에 보인다."""
    for path, data in parsed.items():
        if ".answer-" not in path.name:
            continue
        interview = path.with_name(path.name.split(".", 1)[0] + ".interview.json")
        set_id = (parsed.get(interview) or {}).get("set_id")
        if not set_id or data.get("set_id") != set_id or f".{set_id}.json" not in path.name:
            problems.append(f"{path.relative_to(root).as_posix()}: 질문 세트와 맞지 않습니다")
