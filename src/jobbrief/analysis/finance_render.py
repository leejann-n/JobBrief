"""재무 질의 결과의 표기: 값 서식, 한 줄 답, 거절·실패 문구. 숫자는 모두 DB 결과에서 온다.

LLM은 숫자가 든 문장을 쓰지 않는다. 여기서 템플릿으로 문장을 만들어서 "LLM이 숫자를 지어내는"
경로 자체가 없다. `unsupported_numbers`는 그 보장이 깨지지 않았는지 재는 회귀 검사다.
"""

from __future__ import annotations

import re

from jobbrief.analysis.company import NO_DATA, format_amount
from jobbrief.schemas.finance_qa import AnswerColumn, ColumnKind, FinanceAnswer

REASON_MESSAGES: dict[str, str] = {
    "no_such_year": "적재되지 않은 연도입니다. 적재된 사업연도의 재무만 조회할 수 있습니다.",
    "no_such_metric": "이 DB에 없는 지표입니다. 매출·영업이익·순이익·자산·부채·자본과 "
    "영업이익률·부채비율을 조회할 수 있습니다.",
    "no_data_company": "재무 데이터가 적재된 회사가 아닙니다.",
    "not_financial": "재무 숫자에 대한 질문이 아니라서 답하지 않습니다.",
    "advice_request": "투자 판단이나 전망은 제공하지 않습니다. 공시된 숫자만 조회할 수 있습니다.",
    "ambiguous": "회사나 지표를 하나로 정하지 못했습니다. 회사 이름과 지표를 함께 적어 주세요.",
    "no_rows": "조건에 맞는 데이터가 없습니다.",
}
FAILURE_MESSAGES: dict[str, str] = {
    "llm_output": "질문을 조회 계획으로 바꾸지 못했습니다. 표현을 바꿔 다시 물어봐 주세요.",
    "sql_rejected": "안전 검사를 통과하지 못한 질의라서 실행하지 않았습니다.",
    "sql_timeout": "조회가 너무 오래 걸려 중단했습니다.",
    "sql_error": "조회 중 오류가 나서 결과를 만들지 못했습니다.",
    "bad_calc": "비율·증감률 계산에 쓸 값을 찾지 못했습니다.",
}
SOURCE_NOTE = (
    "출처: DART 사업보고서 재무제표(OpenDART), 연결 기준 우선. 금액은 원 단위 원자료를 "
    "조·억 원으로 줄여 표시했고, 비율·증감률은 코드가 계산했습니다."
)
MAX_SENTENCE_ROWS = 3
# 열 이름만으로 표기 종류를 정할 수 있는 열(LLM이 종류를 잘못 적어도 서식이 틀리지 않게 한다).
KNOWN_KINDS: dict[str, ColumnKind] = {
    "year": "year",
    "corp_code": "text",
    "corp_name": "text",
    "corp_name_eng": "text",
    "fs_div": "text",
    "sj_div": "text",
    "account_id": "text",
    "account_nm": "text",
    "revenue_label": "text",
    "revenue_is_proxy": "count",
    "operating_margin": "percent",
    "debt_ratio": "percent",
    "amount": "amount",
    **dict.fromkeys(
        (
            "revenue",
            "operating_income",
            "net_income",
            "net_income_owners",
            "total_assets",
            "total_liabilities",
            "total_equity",
            "net_interest_income",
        ),
        "amount",
    ),
}
# 라벨을 비웠거나 숫자가 든 라벨을 버릴 때 쓰는 한국어 이름(알려진 열만, 나머지는 열 이름 그대로)
KNOWN_LABELS: dict[str, str] = {
    "corp_name": "회사",
    "corp_name_eng": "영문 이름",
    "year": "연도",
    "fs_div": "구분(연결/별도)",
    "revenue": "매출",
    "operating_income": "영업이익",
    "net_income": "당기순이익",
    "net_income_owners": "지배주주 순이익",
    "total_assets": "자산총계",
    "total_liabilities": "부채총계",
    "total_equity": "자본총계",
    "net_interest_income": "순이자이익",
    "operating_margin": "영업이익률",
    "debt_ratio": "부채비율",
    "revenue_label": "매출 계정",
    "account_nm": "계정",
    "sj_div": "재무제표 구분",
    "amount": "금액",
}
_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def safe_label(label: str | None, fallback: str) -> str:
    """LLM이 적은 열 이름에 숫자가 있으면 쓰지 않고 `fallback`(열 이름)을 쓴다.

    라벨은 한 줄 답에 그대로 들어가므로, 숫자를 허용하면 LLM이 라벨로 숫자를 실어 보낼 수 있다.
    """
    text = (label or "").strip()
    if not text or any(ch.isdigit() for ch in text):
        return fallback
    return text


def _percent(value: float) -> str:
    return f"{value:,.2f}".rstrip("0").rstrip(".") + "%"


def format_cell(value: object, kind: ColumnKind) -> str:
    """셀 하나의 화면 표기. 값이 없으면 '데이터 없음'. 숫자가 아닌 값은 그대로 문자열로 둔다."""
    if value is None:
        return NO_DATA
    if isinstance(value, str) or isinstance(value, bool) or kind == "text":
        return str(value)
    if kind == "amount":
        return format_amount(int(value))  # type: ignore[call-overload]
    if kind == "percent":
        return _percent(float(value))  # type: ignore[arg-type]
    if kind == "year":
        return str(int(value))  # type: ignore[call-overload]
    return f"{value:,}" if isinstance(value, int) else f"{value:,.2f}".rstrip("0").rstrip(".")


def column_kind(name: str, declared: ColumnKind | None, sample: object) -> ColumnKind:
    """열의 표기 종류: 알려진 열 이름 → LLM이 적은 종류 → 값의 모양 순으로 정한다."""
    known = KNOWN_KINDS.get(name.lower())
    if known:
        return known
    if declared:
        return declared
    return "text" if isinstance(sample, str) else "count"


def _row_line(columns: list[AnswerColumn], row: list[str]) -> str:
    """한 행을 한 줄로: 식별 열(텍스트·연도)은 앞에 '·'로 잇고, 값 열은 '라벨 값'으로 쓴다."""
    ident = [v for c, v in zip(columns, row, strict=True) if c.kind in ("text", "year")]
    values = [
        f"{c.label} {v}"
        for c, v in zip(columns, row, strict=True)
        if c.kind not in ("text", "year")
    ]
    head = " · ".join(ident)
    body = ", ".join(values)
    return f"{head}: {body}" if head and body else head or body


def build_sentence(answer: FinanceAnswer) -> str:
    """결과 표에서 한 줄 답을 만든다. 행이 많으면 표를 보라고만 한다(숫자 없음)."""
    if not answer.display_rows:
        return REASON_MESSAGES["no_rows"]
    if len(answer.display_rows) > MAX_SENTENCE_ROWS:
        return "조회 결과가 여러 행입니다. 아래 표를 확인하세요."
    lines = [_row_line(answer.columns, row) for row in answer.display_rows]
    if answer.truncated:
        lines.append("결과가 많아 일부만 보여 줍니다.")
    return "\n".join(lines)


def refusal(question: str, reason: str) -> FinanceAnswer:
    """답할 수 없는 질문의 응답(문구는 사유 코드에서 코드가 만든다)."""
    return FinanceAnswer(
        question=question,
        status="refused",
        reason_code=reason,  # type: ignore[arg-type]
        message=REASON_MESSAGES[reason],
    )


def _normalize(number: str) -> str:
    return number.replace(",", "")


def unsupported_numbers(answer: FinanceAnswer) -> list[str]:
    """한 줄 답에 나온 숫자 중 결과 표에 없는 것. 문장을 코드가 만들기 때문에 항상 비어야 한다."""
    shown = {_normalize(n) for row in answer.display_rows for cell in row for n in _numbers(cell)}
    return [n for n in _numbers(answer.sentence) if _normalize(n) not in shown]


def _numbers(text: str) -> list[str]:
    return _NUMBER_RE.findall(text)
