"""재무 자연어 질의(Phase 12) 스키마."""

from __future__ import annotations

from typing import Literal, get_args

# LLM이 답할 수 없다고 할 때 고르는 사유. 문구는 코드가 만든다(LLM이 쓴 문장에는 숫자가 없다).
# `no_rows`는 SQL은 실행됐지만 결과가 0행일 때 코드가 붙이는 사유다.
ReasonCode = Literal[
    "no_such_year",  # 적재된 사업연도 밖(없는 연도·올해·내년 등)
    "no_such_metric",  # 이 DB에 없는 지표(부문별 매출, 임직원 수 등)
    "no_data_company",  # 재무 데이터가 없는 회사
    "not_financial",  # 재무 숫자 질문이 아님
    "advice_request",  # 투자 판단·전망을 요구함
    "ambiguous",  # 회사·지표를 하나로 정할 수 없음
    "no_rows",  # 실행 결과가 0행(코드가 붙임)
]
REASON_CODES: tuple[str, ...] = get_args(ReasonCode)
