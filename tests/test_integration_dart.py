"""실제 OpenDART를 호출하는 통합 테스트(기본 실행에서 제외, DART_API_KEY 필요)."""

from __future__ import annotations

from pathlib import Path

import pytest

from golden import AMOUNT_FIELDS, load_financial_golden
from jobbrief.config import get_settings
from jobbrief.data.dart.client import DartClient
from jobbrief.data.dart.ingest import ingest_company
from jobbrief.db.connection import connect
from jobbrief.db.metrics import get_key_metrics

SAMSUNG = "00126380"


@pytest.mark.integration
def test_ingest_samsung_electronics(tmp_path: Path) -> None:
    if get_settings().dart_api_key is None:
        pytest.skip("DART_API_KEY가 없습니다")
    conn = connect(tmp_path / "it.db")
    with DartClient(cache_dir=tmp_path / "raw") as client:
        result = ingest_company(SAMSUNG, 3, client=client, conn=conn)
    assert len(result.years) == 3
    metrics = get_key_metrics(SAMSUNG, 3, conn)
    assert len(metrics) == 3
    assert all(m.revenue and m.operating_income is not None and m.net_income for m in metrics)
    assert all(not m.revenue_is_proxy for m in metrics)
    conn.close()


@pytest.mark.integration
def test_matches_financial_golden(tmp_path: Path) -> None:
    """실제 DART 적재 결과가 골든셋(원문 대조값)과 정확히 일치해야 한다."""
    if get_settings().dart_api_key is None:
        pytest.skip("DART_API_KEY가 없습니다")
    golden = [g for g in load_financial_golden() if g["corp_code"] == SAMSUNG]
    conn = connect(tmp_path / "it.db")
    with DartClient(cache_dir=tmp_path / "raw") as client:
        ingest_company(SAMSUNG, 3, client=client, conn=conn)
    by_year = {m.year: m for m in get_key_metrics(SAMSUNG, 5, conn)}
    for g in golden:
        m = by_year[g["year"]]
        assert m.fs_div == g["fs_div"]
        for field in AMOUNT_FIELDS:
            assert getattr(m, field) == g[field], f"{g['year']} {field}"
    conn.close()
