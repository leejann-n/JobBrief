"""채용 공고 파싱: LLM 구조화 → 역량명 정규화·중복 제거 → 근거 구절 환각 검증."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from jobbrief.llm.client import LLMClient
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.posting import PostingAnalysis, Requirement

logger = logging.getLogger(__name__)

POSTING_MAX_TOKENS = 8192

# 정규화된 키(소문자·공백 제거) → 표준 표기. 필요할 때 항목을 추가한다.
SKILL_ALIASES: dict[str, str] = {
    "python": "Python",
    "파이썬": "Python",
    "sql": "SQL",
    "에스큐엘": "SQL",
    "excel": "Excel",
    "엑셀": "Excel",
    "powerpoint": "PowerPoint",
    "파워포인트": "PowerPoint",
    "ppt": "PowerPoint",
    "java": "Java",
    "자바": "Java",
    "javascript": "JavaScript",
    "자바스크립트": "JavaScript",
    "tableau": "Tableau",
    "태블로": "Tableau",
    "영어": "영어",
    "english": "영어",
    "커뮤니케이션": "커뮤니케이션",
    "의사소통": "커뮤니케이션",
    "의사소통능력": "커뮤니케이션",
}

_WS_RE = re.compile(r"\s+")


def skill_key(name: str) -> str:
    """비교용 키: 공백을 모두 없애고 소문자로."""
    return _WS_RE.sub("", name).lower()


def normalize_skill_name(name: str) -> str:
    """역량명을 정리한다: 앞뒤·중복 공백 제거 후 별칭 사전으로 표준 표기를 쓴다."""
    cleaned = _WS_RE.sub(" ", name).strip()
    return SKILL_ALIASES.get(skill_key(cleaned), cleaned)


def _normalize_requirements(requirements: list[Requirement]) -> list[Requirement]:
    """역량명 정규화 후 중복을 합친다. 같은 역량이 필수·우대에 모두 있으면 필수로 둔다."""
    merged: dict[str, Requirement] = {}
    for req in requirements:
        name = normalize_skill_name(req.name)
        key = skill_key(name)
        if not key:
            continue
        existing = merged.get(key)
        if existing is None:
            merged[key] = req.model_copy(update={"name": name})
        elif req.required and not existing.required:
            merged[key] = req.model_copy(update={"name": name})
    removed = len(requirements) - len(merged)
    if removed:
        logger.info("중복 역량 %d개를 합쳤습니다", removed)
    return list(merged.values())


def find_unsupported_evidence(posting_text: str, requirements: list[Requirement]) -> list[str]:
    """`evidence_text`가 공고 원문에 없는 역량 이름들(공백 차이는 무시)."""
    haystack = _WS_RE.sub("", posting_text)
    return [r.name for r in requirements if _WS_RE.sub("", r.evidence_text) not in haystack]


def save_posting(posting: PostingAnalysis, path: Path | str) -> Path:
    """파싱 결과를 JSON으로 저장한다(재파싱 없이 재사용하기 위함)."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(posting.model_dump_json(indent=2), encoding="utf-8")
    return out


def load_posting(path: Path | str) -> PostingAnalysis:
    """`save_posting`으로 저장한 JSON을 읽어 검증한다."""
    return PostingAnalysis.model_validate_json(Path(path).read_text(encoding="utf-8-sig"))


def parse_posting(text: str, *, llm: LLMClient) -> PostingAnalysis:
    """공고 텍스트를 PostingAnalysis로 구조화한다(LLM 1회, 검증 실패 시 +1)."""
    if not text.strip():
        raise ValueError("공고 텍스트가 비어 있습니다")
    prompt = load_prompt("analysis/posting_parser.md", posting_text=text)
    parsed = llm.complete_json(
        prompt.system, prompt.user, PostingAnalysis, max_tokens=POSTING_MAX_TOKENS
    )
    requirements = _normalize_requirements(parsed.requirements)
    for name in find_unsupported_evidence(text, requirements):
        logger.warning("근거 구절이 공고 원문에 없습니다(환각 가능성): %s", name)
    return parsed.model_copy(update={"requirements": requirements})
