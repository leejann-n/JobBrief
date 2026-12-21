"""금액 표기 정리: '435,059백만원' 같은 표기를 '약 4,351억 원'처럼 읽기 쉽게 바꾼다.

LLM에게 단위 환산을 맡기면 계산이 틀릴 수 있어, 환산은 코드가 한다.
프롬프트에도 같은 규칙이 있지만 지켜지지 않은 표기는 여기서 고치고,
고치지 못한 것은 `find_raw_amounts`로 찾아 경고한다.
"""

from __future__ import annotations

import re

_NUM = r"\d{1,3}(?:,\d{3})+|\d+"
# 'N백만원'. 숫자 앞이 숫자·쉼표·소수점이 아니어야 한다.
_MILLION_RE = re.compile(rf"(?<![\d,.])({_NUM})\s*백만\s*원")
# 'N억원' 중 1만 억(=1조) 이상인 것. 'M조 N억원'의 뒷부분은 건드리지 않는다.
_EOK_RE = re.compile(rf"(?<![\d,.조])(?<!조 )({_NUM})\s*억\s*원")
# 읽기 어려운 원시 표기: 쉼표가 든 큰 숫자 + 원/천원/백만원, 또는 1만 억 이상
_RAW_RE = re.compile(r"\d{1,3}(?:,\d{3})+\s*(?:백만|천)?\s*원")
EOK = 10**8
JO = 10**12


def _to_int(token: str) -> int:
    return int(token.replace(",", ""))


def format_won(won: int) -> str:
    """원 단위 금액을 '약 N조 원'/'약 N억 원'으로. 1억 미만은 그대로 '약' 없이 반환."""
    if abs(won) >= JO:
        value = round(won / JO, 1)
        text = f"{value:,.1f}".removesuffix(".0")
        return f"약 {text}조 원"
    if abs(won) >= EOK:
        return f"약 {round(won / EOK):,}억 원"
    return f"{won:,}원"


def humanize_amounts(text: str) -> str:
    """'백만원' 표기와 1만 억 이상의 '억원' 표기를 조·억 단위로 바꾼다."""

    def million(m: re.Match[str]) -> str:
        won = _to_int(m.group(1)) * 10**6
        return format_won(won) if won >= EOK else m.group(0)

    def eok(m: re.Match[str]) -> str:
        won = _to_int(m.group(1)) * EOK
        return format_won(won) if won >= JO else m.group(0)

    return _EOK_RE.sub(eok, _MILLION_RE.sub(million, text))


def find_raw_amounts(text: str) -> list[str]:
    """바꾸지 못한 읽기 어려운 금액 표기(예: '435,059백만원', '12,345,678원')를 찾는다."""
    return [m.group(0) for m in _RAW_RE.finditer(text)]
