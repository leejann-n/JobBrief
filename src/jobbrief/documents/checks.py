"""첨삭 출력의 결정론적 보정(LLM 호출 없음).

- 따옴표 인용: 초안에 없는 문구를 따옴표로 인용했으면 따옴표 기호만 제거한다(내용은 둔다).
  요약·재서술을 원문 인용처럼 보이게 하지 않으려는 장치다.
- 회사명·직무명 보존: 수정 예시의 원문에 공고의 회사명·직무명 "전체 구절"이 있는데 제안에서
  사라지면 그 예시를 버린다. 단어 단위로는 비교하지 않는다("데이터" 같은 흔한 단어 때문).
"""

from __future__ import annotations

import re

MIN_QUOTE_CHARS = 8  # 이보다 짧은 인용("두괄식" 같은 용어)은 문장 인용으로 보지 않는다
_QUOTE_PATTERNS = (
    re.compile(r'"([^"]+)"'),
    re.compile(r"“([^”]+)”"),
    re.compile(r"'([^']+)'"),
    re.compile(r"‘([^’]+)’"),
    re.compile(r"「([^」]+)」"),
)
_ELLIPSIS = re.compile(r"…|\.{3}")
_PARENTHESES = re.compile(r"\([^)]*\)|（[^）]*）")


def squash(text: str) -> str:
    """공백을 모두 없앤 문자열(공백 차이를 무시한 비교용)."""
    return "".join(text.split())


def _fragments(quoted: str) -> list[str]:
    return [part.strip(" .,") for part in _ELLIPSIS.split(quoted)]


def quotes_in(text: str) -> list[str]:
    """따옴표 안의 문구를 뽑는다. 말줄임표(…, ...)로 이어진 인용은 조각마다 따로 낸다."""
    found: list[str] = []
    for pattern in _QUOTE_PATTERNS:
        for match in pattern.findall(text):
            found += _fragments(match)
    return [q for q in found if len(squash(q)) >= MIN_QUOTE_CHARS]


def strip_unverbatim_quotes(text: str, draft: str) -> tuple[str, int]:
    """초안에 없는 문구가 든 따옴표의 기호를 제거한다. (바뀐 텍스트, 제거한 따옴표 수)."""
    squashed_draft = squash(draft)
    removed = 0

    def _repl(match: re.Match[str]) -> str:
        nonlocal removed
        inner = match.group(1)
        checked = [p for p in _fragments(inner) if len(squash(p)) >= MIN_QUOTE_CHARS]
        if any(squash(p) not in squashed_draft for p in checked):
            removed += 1
            return inner
        return match.group(0)

    for pattern in _QUOTE_PATTERNS:
        text = pattern.sub(_repl, text)
    return text, removed


def protected_terms(company_name: str, job_title: str) -> list[str]:
    """보존할 구절: 회사명과 직무명 전체(괄호 부분은 뺀다, 예: "(신입)")."""
    terms = [company_name.strip(), _PARENTHESES.sub("", job_title).strip()]
    return list(dict.fromkeys(t for t in terms if t))


def lost_terms(original: str, suggestion: str, terms: list[str]) -> list[str]:
    """원문에는 있는데 제안에서 사라진 보존 구절(공백 차이 무시)."""
    orig, sugg = squash(original), squash(suggestion)
    return [t for t in terms if squash(t) in orig and squash(t) not in sugg]
