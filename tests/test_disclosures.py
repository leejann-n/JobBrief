"""공시 분류·선택과 "요즘 이 회사는" 공시 목록 테스트(가짜 DART, LLM 없음)."""

from __future__ import annotations

from datetime import date

from jobbrief.analysis.disclosures import (
    build_disclosure_digest,
    classify_disclosure,
    select_disclosures,
)

TODAY = date(2026, 12, 11)


def _row(nm: str, dt: str = "20261205", no: str = "20261205000001", flr: str = "회사") -> dict:
    return {"report_nm": nm, "rcept_dt": dt, "rcept_no": no, "flr_nm": flr}


def test_classify_priorities() -> None:
    assert classify_disclosure("임원ㆍ주요주주특정증권등소유상황보고서") is None
    assert classify_disclosure("주식등의대량보유상황보고서(일반)") is None
    assert classify_disclosure("특수관계인과의보험거래") is None
    assert classify_disclosure("분기보고서 (2026.09)") == "low"
    assert classify_disclosure("주요사항보고서(유상증자결정)") == "high"
    assert classify_disclosure("영업(잠정)실적(공정공시)  ") == "high"
    assert classify_disclosure("기업설명회(IR)개최") == "normal"


def test_select_orders_by_priority_and_dedups_same_day() -> None:
    rows = [
        _row("분기보고서 (2026.09)", no="1"),
        _row("영업(잠정)실적(공정공시)", dt="20261201", no="2"),
        _row("영업(잠정)실적(공정공시)", dt="20261201", no="3"),  # 같은 날 같은 제목
        _row("임원ㆍ주요주주특정증권등소유상황보고서", no="4"),
    ]
    out = select_disclosures(rows)
    assert [d.rcept_no for d in out] == ["2", "1"]
    assert out[0].priority == "high" and out[1].priority == "low"
    assert out[0].url.endswith("rcpNo=2")


def test_correction_drops_original() -> None:
    rows = [
        _row("주요사항보고서(유상증자결정)", dt="20261201", no="1"),
        _row("[기재정정]주요사항보고서(유상증자결정)", dt="20261203", no="2"),
    ]
    assert [d.rcept_no for d in select_disclosures(rows)] == ["2"]


def test_limit() -> None:
    rows = [_row(f"기타경영사항{i}", dt=f"202612{i:02d}", no=str(i)) for i in range(1, 20)]
    assert len(select_disclosures(rows, limit=5)) == 5


# ---------- 공시 목록 다이제스트 ----------
class FakeDart:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, str, str]] = []

    def disclosures(self, corp_code: str, bgn: str, end: str, pblntf_ty: str | None = None):
        self.calls.append((corp_code, bgn, end))
        return self.rows


def test_digest_lists_selected_disclosures_newest_first() -> None:
    dart = FakeDart(
        [
            _row("주요사항보고서(유상증자결정)", dt="20261101", no="1"),  # high, 오래됨
            _row("기업설명회(IR)개최", dt="20261209", no="2"),  # normal, 최신
        ]
    )

    digest = build_disclosure_digest("00000001", dart_client=dart, days=60, today=TODAY)

    assert [d.rcept_no for d in digest.disclosures] == ["2", "1"]
    assert digest.requested_days == 60 and digest.topics == []
    assert dart.calls == [("00000001", "20261012", "20261211")]


def test_digest_is_empty_without_company_or_dart() -> None:
    dart = FakeDart([_row("주요사항보고서(유상증자결정)")])

    assert build_disclosure_digest(None, dart_client=dart, days=60).disclosures == []
    assert build_disclosure_digest("1", dart_client=None, days=60).disclosures == []
    assert dart.calls == []
