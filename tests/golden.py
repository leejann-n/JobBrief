"""재무 골든셋(data/eval/financial_golden.csv) 로더. 금액은 원 단위 int."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

GOLDEN_PATH = Path(__file__).parent.parent / "data" / "eval" / "financial_golden.csv"
AMOUNT_FIELDS = (
    "revenue",
    "operating_income",
    "net_income",
    "net_income_owners",
    "total_liabilities",
    "total_equity",
)


def load_financial_golden(path: Path = GOLDEN_PATH) -> list[dict[str, Any]]:
    """골든셋 행을 읽는다. 금액 칸이 비어 있으면 None."""
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for row in rows:
        row["year"] = int(row["year"])
        for field in AMOUNT_FIELDS:
            row[field] = int(row[field]) if row[field] else None
    return rows
