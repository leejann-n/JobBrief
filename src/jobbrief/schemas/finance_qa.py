"""재무 자연어 질의(Phase 12) 스키마."""

from __future__ import annotations

from typing import Literal, get_args

from pydantic import BaseModel, Field, model_validator

# LLM이 답할 수 없다고 할 때 고르는 사유. 문구는 코드가 만든다(LLM이 쓴 문장에는 숫자가 없다).
# `no_rows`는 SQL은 실행됐지만 결과가 0행일 때 코드가 붙이는 사유다(LLM은 쓰지 않는다).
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

ColumnKind = Literal["amount", "percent", "count", "year", "text"]
CalcOp = Literal["growth_percent", "ratio_percent"]
Status = Literal["answered", "refused", "failed"]
FailureKind = Literal[
    "llm_output",  # LLM 출력이 JSON·스키마를 어김(재시도 후에도)
    "sql_rejected",  # 안전 검증 거부
    "sql_timeout",  # 실행 시간 초과
    "sql_error",  # 실행 오류
    "bad_calc",  # 계산(calc)이 가리키는 열이 없거나 숫자가 아님
]
SQL_FAILURES: tuple[str, ...] = ("sql_rejected", "sql_timeout", "sql_error")


class ColumnSpec(BaseModel):
    """SQL 결과 열 하나의 표시 방법. 알려진 열(예: operating_margin)은 코드가 정한 종류를 쓴다."""

    name: str
    label: str
    kind: ColumnKind = "text"


class CalcSpec(BaseModel):
    """코드가 계산할 파생 열. 값은 같은 행의 두 결과 열에서 가져온다(SQL 나눗셈 대신).

    - growth_percent: (a − b) / b × 100 (a=최근, b=이전), 소수 1자리
    - ratio_percent: a / b × 100 (a=분자, b=분모), 소수 2자리
    """

    op: CalcOp
    a: str
    b: str
    name: str
    label: str


class SqlPlan(BaseModel):
    """LLM이 질문마다 내는 계획: SQL과 표시 정보만. 숫자가 든 문장은 포함하지 않는다."""

    answerable: bool
    reason_code: ReasonCode | None = None
    sql: str | None = None
    columns: list[ColumnSpec] = Field(default_factory=list)
    calcs: list[CalcSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> SqlPlan:
        if self.answerable:
            if not (self.sql and self.sql.strip()):
                raise ValueError("answerable=true이면 sql이 필요합니다")
        elif self.reason_code is None or self.reason_code == "no_rows":
            raise ValueError("answerable=false이면 reason_code(no_rows 제외)가 필요합니다")
        return self


class AnswerColumn(BaseModel):
    """화면에 보이는 열."""

    name: str
    label: str
    kind: ColumnKind


class FinanceAnswer(BaseModel):
    """질의 결과. 표·문장의 숫자는 모두 코드가 DB 결과로 만든다."""

    question: str
    status: Status
    reason_code: ReasonCode | None = None
    failure: FailureKind | None = None
    message: str = ""  # 거절·실패 문구(코드가 만든다)
    attempted_sql: bool = False  # LLM이 SQL을 냈는가(SQL 오류율의 분모)
    sql: str | None = None  # 실제로 실행한(검증된) SQL
    columns: list[AnswerColumn] = Field(default_factory=list)
    rows: list[list[int | float | str | None]] = Field(default_factory=list)  # 원자료
    display_rows: list[list[str]] = Field(default_factory=list)  # 화면 표기
    sentence: str = ""
    truncated: bool = False
    source_note: str = ""


class FinanceQaExample(BaseModel):
    """데모 모드가 보여 주는 저장된 질의 하나(`data/demo/finance_qa.json`)."""

    id: str
    kind: str  # single | year_compare | corp_compare | ratio | refusal
    answer: FinanceAnswer


class FinanceQaDemo(BaseModel):
    """데모용 저장 질의 모음. 생성 시점(`as_of`)과 모델을 함께 남긴다."""

    as_of: str
    model: str
    examples: list[FinanceQaExample] = Field(min_length=1)
