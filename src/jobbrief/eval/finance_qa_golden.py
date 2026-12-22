"""E2 골든: 질문 파일 로드와 정답(기대 값) 계산.

- 정답은 E1 골든 CSV(DART 원문에서 사람이 확인한 값)의 **`verified=y` 행에서만** 계산한다.
  파이프라인 결과·DB 값은 정답으로 쓰지 않는다. 검증 전 행을 쓰는 질문은 정답 계산에서 거부한다.
- 비율·증감률은 서비스 코드와 같은 함수(`ratio_percent`, `growth_percent`)로 계산한다.
  정의를 새로 만들지 않아야 "계산 규칙 불일치"가 아니라 "질의 능력"만 잰다.
- 상대 연도 표현("작년", "재작년", "올해")은 기준일 `AS_OF`로 해석한 연도를 질문 파일에 적어 둔다.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from jobbrief.analysis.company import growth_percent
from jobbrief.db.metrics import ratio_percent
from jobbrief.eval.financial import GoldenRow
from jobbrief.schemas.finance_qa import REASON_CODES

AS_OF = date(2026, 12, 21)  # 상대 연도의 기준일: 작년=2025, 재작년=2024, 올해=2026(미적재)
Metric = Literal[
    "revenue",
    "operating_income",
    "net_income",
    "net_income_owners",
    "total_liabilities",
    "total_equity",
]
QUESTION_TYPES = (
    "single",
    "year_compare",
    "corp_compare",
    "ratio",
    "unanswerable",
    "absent_account",
)
# 금융업처럼 매출 계정이 없어 골든의 매출이 None인 질문(Phase 14 확장 시험셋)의 화면 안내 문구.
# 파이프라인의 `revenue_label`("금융업: 매출 계정 없음")에 들어 있는 문구다.
ABSENT_NOTICE = "매출 계정 없음"


class Ref(BaseModel):
    """골든 값 하나를 가리키는 (회사, 연도, 지표)."""

    corp: str
    year: int
    metric: Metric


class ValueCell(Ref):
    """원 단위 금액 그대로."""

    kind: Literal["value"]


class DerivedCell(BaseModel):
    """서비스가 정의한 비율(×100, 소수 2자리): 영업이익률=영업이익/매출, 부채비율=부채/자본."""

    kind: Literal["derived"]
    name: Literal["operating_margin", "debt_ratio"]
    corp: str
    year: int


class GrowthCell(BaseModel):
    """증감률(%) = (to-from)/from×100, 소수 1자리. 서비스의 `growth_percent`와 같다."""

    kind: Literal["growth"]
    corp: str
    metric: Metric
    from_year: int
    to_year: int


class RatioOfCell(BaseModel):
    """두 값의 비율(%) = num/den×100, 소수 2자리. 서비스의 `ratio_percent`와 같다."""

    kind: Literal["ratio_of"]
    num: Ref
    den: Ref


class YearCell(BaseModel):
    """ "언제인가" 질문의 정답 연도."""

    kind: Literal["year"]
    value: int


Cell = Annotated[
    ValueCell | DerivedCell | GrowthCell | RatioOfCell | YearCell, Field(discriminator="kind")
]


class Expect(BaseModel):
    """채점 기대값. 답할 수 있는 질문은 cells+max_rows, 없는 질문은 reasons.

    `absent`는 골든이 "None이 정답"인 값(금융업 매출)을 묻는 질문이다. 거절이 아니라
    `answered`로 값 없음과 안내 문구를 보여 주고 숫자는 하나도 내지 않아야 정답이다.
    """

    cells: list[Cell] = []
    max_rows: int | None = None
    reasons: list[str] = []  # 이 중 하나로 거절하면 정답
    absent: list[Ref] = []  # 값이 없는 것이 정답인 (회사, 연도, 지표). 지표는 revenue만 허용

    @model_validator(mode="after")
    def _shape(self) -> Expect:
        kinds = [bool(self.cells), bool(self.reasons), bool(self.absent)]
        if sum(kinds) != 1:
            raise ValueError(
                "cells(답할 수 있음)·reasons(답할 수 없음)·absent(값 없음이 정답) "
                "중 하나만 있어야 합니다"
            )
        if (self.cells or self.absent) and not self.max_rows:
            raise ValueError("답할 수 있는 질문은 max_rows가 필요합니다")
        if any(ref.metric != "revenue" for ref in self.absent):
            raise ValueError("absent는 매출(revenue)만 지원합니다")
        unknown = set(self.reasons) - set(REASON_CODES)
        if unknown:
            raise ValueError(f"알 수 없는 사유 코드: {sorted(unknown)}")
        return self


class Question(BaseModel):
    """질문 한 개."""

    id: str
    type: Literal[
        "single", "year_compare", "corp_compare", "ratio", "unanswerable", "absent_account"
    ]
    question: str
    expect: Expect

    @model_validator(mode="after")
    def _type_matches_expect(self) -> Question:
        if (self.type == "unanswerable") != bool(self.expect.reasons):
            raise ValueError(f"{self.id}: unanswerable 유형과 reasons가 일치해야 합니다")
        if (self.type == "absent_account") != bool(self.expect.absent):
            raise ValueError(f"{self.id}: absent_account 유형과 absent가 일치해야 합니다")
        return self


def load_questions(path: Path) -> list[Question]:
    """JSONL 질문 파일을 읽는다. id 중복이나 형식 오류는 줄 번호와 함께 ValueError."""
    questions: list[Question] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            questions.append(Question.model_validate(json.loads(line)))
        except ValueError as exc:
            raise ValueError(f"{path.name}:{line_no}: {exc}") from exc
    ids = [q.id for q in questions]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path.name}: id가 중복됩니다")
    return questions


def _lookup(rows: list[GoldenRow], corp: str, year: int, metric: str) -> int:
    """검증된 골든 행에서 금액 하나. 행이 없거나 검증 전이거나 값이 비어 있으면 ValueError."""
    for row in rows:
        if row.corp_name == corp and row.year == year:
            if not row.verified:
                raise ValueError(f"{corp} {year}: 검증되지 않은 골든 행은 정답으로 쓸 수 없습니다")
            value = row.expected.get(metric)
            if value is None:
                raise ValueError(f"{corp} {year} {metric}: 골든 값이 비어 있습니다")
            return value
    raise ValueError(f"{corp} {year}: 골든 행이 없습니다")


def require_absent(ref: Ref, golden: list[GoldenRow]) -> None:
    """골든이 이 값을 "없음(None)이 정답"으로 검증한 행인지 확인한다. 아니면 ValueError."""
    for row in golden:
        if row.corp_name == ref.corp and row.year == ref.year:
            if not row.verified:
                raise ValueError(
                    f"{ref.corp} {ref.year}: 검증되지 않은 골든 행은 정답으로 쓸 수 없습니다"
                )
            if row.expected.get(ref.metric) is not None:
                raise ValueError(
                    f"{ref.corp} {ref.year} {ref.metric}: 골든에 값이 있어 absent가 아닙니다"
                )
            return
    raise ValueError(f"{ref.corp} {ref.year}: 골든 행이 없습니다")


def expected_value(cell: Cell, golden: list[GoldenRow]) -> int | float:
    """기대 셀의 정답 값. 금액은 정수(원), 비율·증감률은 서비스와 같은 반올림의 실수."""
    if isinstance(cell, YearCell):
        return cell.value
    if isinstance(cell, ValueCell):
        return _lookup(golden, cell.corp, cell.year, cell.metric)
    if isinstance(cell, DerivedCell):
        top, bottom = (
            ("operating_income", "revenue")
            if cell.name == "operating_margin"
            else ("total_liabilities", "total_equity")
        )
        value = ratio_percent(
            _lookup(golden, cell.corp, cell.year, top),
            _lookup(golden, cell.corp, cell.year, bottom),
        )
    elif isinstance(cell, GrowthCell):
        value = growth_percent(
            _lookup(golden, cell.corp, cell.to_year, cell.metric),
            _lookup(golden, cell.corp, cell.from_year, cell.metric),
        )
    else:
        value = ratio_percent(
            _lookup(golden, cell.num.corp, cell.num.year, cell.num.metric),
            _lookup(golden, cell.den.corp, cell.den.year, cell.den.metric),
        )
    if value is None:
        raise ValueError(f"계산할 수 없는 골든 셀입니다: {cell}")
    return value


def expected_values(question: Question, golden: list[GoldenRow]) -> list[int | float]:
    """질문의 기대 셀들을 모두 계산한다(답할 수 없는 질문이면 빈 목록)."""
    return [expected_value(c, golden) for c in question.expect.cells]
