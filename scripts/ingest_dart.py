"""DART에서 기업 재무를 수집해 SQLite에 적재하고 핵심 지표를 출력한다."""

from __future__ import annotations

import argparse
import logging
import sys

from jobbrief.config import ensure_dirs, get_settings
from jobbrief.data.dart.client import DartClient, DartError
from jobbrief.data.dart.corp_codes import (
    load_corp_codes,
    pick_unique_candidate,
    search_company,
)
from jobbrief.data.dart.ingest import ingest_company
from jobbrief.db.connection import connect
from jobbrief.db.metrics import get_key_metrics
from jobbrief.logging_setup import setup_logging
from jobbrief.schemas.company import FinancialYear

logger = logging.getLogger("ingest_dart")


def _eok(value: int | None) -> str:
    """원 → 억원 문자열."""
    return "-" if value is None else f"{value / 1e8:,.0f}"


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value:.1f}%"


def format_metrics(metrics: list[FinancialYear]) -> str:
    """key_metrics 표(억원 단위)를 문자열로 만든다."""
    header = [
        "연도",
        "기준",
        "매출액",
        "영업이익",
        "순이익",
        "순이익(지배)",
        "영업이익률",
        "부채비율",
    ]
    show_nii = any(m.net_interest_income is not None for m in metrics)
    if show_nii:
        header.insert(4, "순이자이익")
    lines = [header]
    notes: list[str] = []
    for m in metrics:
        star = "*" if m.revenue_is_proxy else ""
        row = [
            str(m.year),
            m.fs_div,
            _eok(m.revenue) + star,
            _eok(m.operating_income),
            _eok(m.net_income),
            _eok(m.net_income_owners),
            _pct(m.operating_margin) + star,
            _pct(m.debt_ratio),
        ]
        if show_nii:
            row.insert(4, _eok(m.net_interest_income))
        lines.append(row)
        if m.revenue_is_proxy:
            notes.append(f"  * {m.year}년 매출·영업이익률은 대체 계정 '{m.revenue_label}' 기준")
        elif m.revenue is None and m.revenue_label:
            notes.append(f"  {m.year}년 매출: {m.revenue_label}")
    widths = [max(len(row[i]) for row in lines) for i in range(len(header))]
    out = ["  ".join(c.rjust(w) for c, w in zip(row, widths, strict=True)) for row in lines]
    return "\n".join(["[단위: 억원]", *out, *notes])


def main(argv: list[str] | None = None) -> int:
    """CLI 진입점. 후보가 여러 개이면 목록만 보여주고 종료코드 2."""
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--corp", help="회사명")
    group.add_argument("--corp-code", help="DART 고유번호 8자리 (예: 00126380)")
    parser.add_argument("--years", type=int, default=3)
    parser.add_argument("--refresh-corp-codes", action="store_true")
    args = parser.parse_args(argv)

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    settings = get_settings()
    setup_logging()
    ensure_dirs(settings)
    conn = connect()
    try:
        with DartClient() as client:
            count = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
            if args.refresh_corp_codes or count == 0:
                load_corp_codes(client, conn)

            corp_code = args.corp_code
            if corp_code is None:
                candidates = search_company(conn, args.corp)
                chosen = pick_unique_candidate(candidates)
                if chosen is None:
                    print(
                        f"'{args.corp}' 후보가 {len(candidates)}개입니다. --corp-code로 지정하세요."
                    )
                    for c in candidates:
                        listed = c.stock_code or "비상장"
                        tag = f"[{c.match_type} {c.score}]"
                        print(f"  {c.corp_code}  {c.corp_name}  ({listed})  {tag}")
                    return 2
                logger.info("자동 선택: %s (%s)", chosen.corp_name, chosen.match_type)
                corp_code = chosen.corp_code

            result = ingest_company(corp_code, args.years, client=client, conn=conn)
            name = conn.execute(
                "SELECT corp_name FROM companies WHERE corp_code = ?", (corp_code,)
            ).fetchone()
            print(f"{name[0] if name else corp_code} ({corp_code})")
            if result.missing_years:
                print(f"데이터 없는 연도: {sorted(result.missing_years)}")
            metrics = get_key_metrics(corp_code, args.years, conn)
            print(format_metrics(metrics) if metrics else "적재된 재무 데이터가 없습니다.")
    except DartError as exc:
        logger.error("%s", exc)
        return 1
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
