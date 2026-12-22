"""E1 재무 골든셋 평가: 골든 CSV와 `get_key_metrics()` 결과의 정확 일치율.

- 골든 CSV는 DART 원문에서 직접 입력한다(파이프라인 값을 복사하지 않는다). 누가 원문과 대조했는지는
  `verified_by` 열(human/claude 등)에 적고, 결과의 "검증 주체별 정확도"로 나눠 본다.
- `verified=y`인 행만 채점한다. 검증된 행에서 금액 칸이 비어 있으면 "None이 정답"이다
  (매출 계정이 없는 금융업 등). 아직 안 채운 행은 `verified=n`으로 둔다.
- 비교는 원 단위 정확 일치다.
"""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

from pydantic import BaseModel

from jobbrief.db.metrics import get_key_metrics
from jobbrief.eval.common import SuiteResult, today_str

AMOUNT_FIELDS = (
    "revenue",
    "operating_income",
    "net_income",
    "net_income_owners",
    "total_liabilities",
    "total_equity",
)
REQUIRED_COLUMNS = {"corp_code", "corp_name", "year", "fs_div", "verified", "unit", *AMOUNT_FIELDS}
TARGET_ACCURACY = 0.95  # docs/EVALUATION.md E1 목표
YEARS_LOOKUP = 20  # DB에 적재된 연도를 모두 훑기 위한 상한
NOT_LOADED = "(적재 없음)"
UNMARKED_VERIFIER = "(미표기)"

_TRUE = {"y", "yes", "true", "1"}
_FALSE = {"n", "no", "false", "0"}


class GoldenRow(BaseModel):
    """골든셋 한 행(회사·연도·연결/별도 기준)."""

    corp_code: str
    corp_name: str
    year: int
    fs_div: str
    verified: bool
    expected: dict[str, int | None]  # 비어 있으면 None이 정답
    source_note: str = ""
    verified_by: str = ""  # 검증 주체(human/claude 등). 열이 없거나 비어 있으면 미표기

    @property
    def case_id(self) -> str:
        """실패 사례 표시용 이름."""
        return f"{self.corp_name}-{self.year}"


def _parse_amount(raw: str, where: str) -> int | None:
    text = raw.strip().replace(",", "")
    if not text:
        return None
    try:
        return int(text)
    except ValueError as exc:
        raise ValueError(f"{where}: 금액은 원 단위 정수여야 합니다: {raw!r}") from exc


def _parse_verified(raw: str, where: str) -> bool:
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ValueError(f"{where}: verified는 y 또는 n이어야 합니다: {raw!r}")


def load_golden(path: Path) -> list[GoldenRow]:
    """골든 CSV를 읽는다. 형식이 틀리면 행 위치와 함께 ValueError."""
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path.name}: 필수 열이 없습니다: {sorted(missing)}")
        rows: list[GoldenRow] = []
        for line_no, rec in enumerate(reader, start=2):
            where = f"{path.name}:{line_no}"
            if rec["unit"].strip() != "KRW":
                raise ValueError(f"{where}: unit은 KRW(원 단위)여야 합니다: {rec['unit']!r}")
            rows.append(
                GoldenRow(
                    corp_code=rec["corp_code"].strip(),
                    corp_name=rec["corp_name"].strip(),
                    year=int(rec["year"]),
                    fs_div=rec["fs_div"].strip(),
                    verified=_parse_verified(rec["verified"], where),
                    expected={f: _parse_amount(rec[f], where) for f in AMOUNT_FIELDS},
                    source_note=(rec.get("source_note") or "").strip(),
                    verified_by=(rec.get("verified_by") or "").strip(),
                )
            )
    return rows


def _ratio(correct: int, total: int) -> float:
    return round(correct / total, 4) if total else 0.0


def evaluate_financial(
    golden: list[GoldenRow], conn: sqlite3.Connection, *, golden_path: str = ""
) -> SuiteResult:
    """검증된 골든 행마다 지표 6개를 파이프라인 결과와 비교한다."""
    verified = [r for r in golden if r.verified]
    by_metric = {f: [0, 0] for f in AMOUNT_FIELDS}  # [맞음, 전체]
    by_company: dict[str, list[int]] = {}
    by_verifier: dict[str, list[int]] = {}
    failures: list[dict] = []
    fs_div_ok = 0
    notes: list[str] = []

    for row in verified:
        years = {fy.year: fy for fy in get_key_metrics(row.corp_code, YEARS_LOOKUP, conn)}
        fy = years.get(row.year)
        if fy is None:
            notes.append(f"{row.case_id}: DB에 적재된 {row.year}년 재무가 없습니다")
        elif fy.fs_div == row.fs_div:
            fs_div_ok += 1
        else:
            failures.append(
                {
                    "case": row.case_id,
                    "metric": "fs_div",
                    "expected": row.fs_div,
                    "actual": fy.fs_div,
                }
            )
        company = by_company.setdefault(row.corp_name, [0, 0])
        verifier = by_verifier.setdefault(row.verified_by or UNMARKED_VERIFIER, [0, 0])
        for field in AMOUNT_FIELDS:
            expected = row.expected[field]
            actual = NOT_LOADED if fy is None else getattr(fy, field)
            ok = actual == expected
            by_metric[field][1] += 1
            company[1] += 1
            verifier[1] += 1
            if ok:
                by_metric[field][0] += 1
                company[0] += 1
                verifier[0] += 1
                continue
            fail = {"case": row.case_id, "metric": field, "expected": expected, "actual": actual}
            if field == "revenue" and fy is not None and fy.revenue_is_proxy:
                fail["actual_label"] = fy.revenue_label  # 대체 계정으로 채워진 값
            failures.append(fail)

    total = sum(t for _, t in by_metric.values())
    correct = sum(c for c, _ in by_metric.values())
    accuracy = _ratio(correct, total)
    return SuiteResult(
        suite="financial",
        run_date=today_str(),
        metrics={
            "accuracy": accuracy,
            "target": TARGET_ACCURACY,
            "passed": bool(total) and accuracy >= TARGET_ACCURACY,
            "values_checked": total,
            "rows_scored": len(verified),
            "rows_skipped_unverified": len(golden) - len(verified),
            "fs_div_accuracy": _ratio(fs_div_ok, len(verified)),
        },
        breakdown={
            "지표별 정확도": {f: _ratio(c, t) for f, (c, t) in by_metric.items()},
            "회사별 정확도": {name: _ratio(c, t) for name, (c, t) in by_company.items()},
            "검증 주체별 정확도": {name: _ratio(c, t) for name, (c, t) in by_verifier.items()},
            "검증 주체별 확인 값 수": {name: float(t) for name, (_, t) in by_verifier.items()},
        },
        failures=failures,
        config={"golden": golden_path},
        notes=notes or ([] if verified else ["검증된(verified=y) 행이 없어 채점하지 않았습니다"]),
    )
