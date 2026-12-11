"""사업보고서 조회·다운로드: 후보 우선순위, 정정본/첨부정정 처리, ZIP 본문 선택, 캐시."""

from __future__ import annotations

import io
import zipfile
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from jobbrief.data.dart.report_fetcher import (
    ReportNotFoundError,
    download_report,
    find_business_report_candidates,
    find_latest_business_report,
)


def _row(rcept_no: str, rcept_dt: str, report_nm: str) -> dict[str, Any]:
    return {
        "corp_code": "00382199",
        "corp_name": "신한지주",
        "rcept_no": rcept_no,
        "rcept_dt": rcept_dt,
        "report_nm": report_nm,
    }


ROWS = [
    _row("20261116001624", "20261116", "분기보고서 (2026.09)"),
    _row("20261007000218", "20261007", "[기재정정]사업보고서 (2025.12)"),
    _row("20260814003306", "20260814", "반기보고서 (2026.06)"),
    _row("20260318000826", "20260318", "사업보고서 (2025.12)"),
    _row("20260320000001", "20260320", "[첨부정정]사업보고서 (2025.12)"),
    _row("20250318000993", "20250318", "사업보고서 (2024.12)"),
]


class FakeClient:
    def __init__(self, tmp: Path, rows: list[dict[str, Any]], zips: dict[str, bytes] | None = None):
        self.cache_dir = tmp
        self._rows = rows
        self._zips = zips or {}
        self.document_calls: list[str] = []
        self.disclosure_args: tuple[Any, ...] = ()

    def disclosures(self, corp_code: str, bgn: str, end: str, ty: str | None = None) -> list[Any]:
        self.disclosure_args = (corp_code, bgn, end, ty)
        return self._rows

    def document(self, rcept_no: str) -> bytes | None:
        self.document_calls.append(rcept_no)
        return self._zips.get(rcept_no)


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


def test_candidates_correction_first_then_original(tmp_path: Path) -> None:
    client = FakeClient(tmp_path, ROWS)
    cands = find_business_report_candidates(client, "00382199", today=date(2026, 12, 11))  # type: ignore[arg-type]
    # 반기·분기·첨부정정·이전 사업연도는 제외, 정정본이 원본보다 앞
    assert [c.rcept_no for c in cands] == ["20261007000218", "20260318000826"]
    assert cands[0].is_correction and not cands[1].is_correction
    assert {c.bsns_year for c in cands} == {2025}
    assert client.disclosure_args == ("00382199", "20241211", "20261211", "A")


def test_latest_report_prefers_newest_correction(tmp_path: Path) -> None:
    rows = [
        *ROWS,
        _row("20270101000001", "20270101", "[기재정정]사업보고서 (2025.12)"),
    ]
    client = FakeClient(tmp_path, rows)
    ref = find_latest_business_report(client, "00382199", today=date(2027, 2, 1))  # type: ignore[arg-type]
    assert ref is not None and ref.rcept_no == "20270101000001"


def test_no_business_report_returns_none(tmp_path: Path) -> None:
    client = FakeClient(tmp_path, [_row("1", "20260101", "분기보고서 (2026.03)")])
    assert find_latest_business_report(client, "00382199") is None  # type: ignore[arg-type]


def test_download_extracts_only_main_document_and_caches(tmp_path: Path) -> None:
    rcept = "20260318000826"
    data = _zip(
        {
            f"{rcept}_00760.xml": "<ATTACH/>",
            f"{rcept}.xml": "<DOCUMENT>본문</DOCUMENT>",
            f"{rcept}_00761.xml": "<ATTACH2/>",
        }
    )
    client = FakeClient(tmp_path, [], {rcept: data})
    path = download_report(client, rcept)  # type: ignore[arg-type]
    assert path == tmp_path / "reports" / rcept / f"{rcept}.xml"
    assert path.read_text(encoding="utf-8") == "<DOCUMENT>본문</DOCUMENT>"
    assert [p.name for p in path.parent.iterdir()] == [f"{rcept}.xml"]  # 첨부는 풀지 않는다
    download_report(client, rcept)  # type: ignore[arg-type]
    assert client.document_calls == [rcept]  # 두 번째는 캐시


def test_download_ignores_member_paths(tmp_path: Path) -> None:
    rcept = "20260318000826"
    client = FakeClient(tmp_path / "cache", [], {rcept: _zip({f"../../evil/{rcept}.xml": "<D/>"})})
    path = download_report(client, rcept)  # type: ignore[arg-type]
    assert path.parent == tmp_path / "cache" / "reports" / rcept
    assert not (tmp_path / "evil").exists()


def test_download_missing_file_or_main_document_raises(tmp_path: Path) -> None:
    client = FakeClient(tmp_path, [], {"A": _zip({"A_00760.xml": "<X/>"})})
    with pytest.raises(ReportNotFoundError):
        download_report(client, "A")  # type: ignore[arg-type]  # 본문 XML 없음
    with pytest.raises(ReportNotFoundError):
        download_report(client, "B")  # type: ignore[arg-type]  # 파일 없음
