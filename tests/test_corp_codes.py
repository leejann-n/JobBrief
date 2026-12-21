"""고유번호 적재와 회사명 검색."""

from __future__ import annotations

import sqlite3
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from jobbrief.data.dart.corp_codes import (
    load_corp_codes,
    normalize_company_name,
    parse_corp_codes_zip,
    pick_unique_candidate,
    search_company,
)
from jobbrief.db.connection import connect

FIXTURES = Path(__file__).parent / "fixtures" / "dart"


def _zip_bytes() -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("CORPCODE.xml", (FIXTURES / "corpCode_small.xml").read_bytes())
    return buf.getvalue()


class FakeClient:
    def corp_codes(self) -> bytes:
        return _zip_bytes()


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    c = connect(tmp_path / "t.db")
    load_corp_codes(FakeClient(), c)  # type: ignore[arg-type]
    return c


def test_normalize_company_name() -> None:
    assert normalize_company_name("(주) 삼성 전자") == "삼성전자"
    assert normalize_company_name("주식회사 한빛소프트") == "한빛소프트"
    assert normalize_company_name("㈜KB금융") == "kb금융"


def test_parse_blank_stock_code_is_none() -> None:
    rows = {r["corp_code"]: r for r in parse_corp_codes_zip(_zip_bytes())}
    assert rows["00999901"]["stock_code"] is None
    assert rows["00126380"]["stock_code"] == "005930"
    assert rows["00126380"]["corp_name_eng"] == "SAMSUNG ELECTRONICS CO,.LTD"


def test_load_is_idempotent_and_keeps_profile(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE companies SET induty_code = '264' WHERE corp_code = '00126380'")
    conn.commit()
    load_corp_codes(FakeClient(), conn)  # type: ignore[arg-type]
    assert conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0] == 8
    # corpCode 재적재가 기업개황 필드를 지우지 않는다
    assert (
        conn.execute("SELECT induty_code FROM companies WHERE corp_code='00126380'").fetchone()[0]
        == "264"
    )


def test_exact_match_listed_first(conn: sqlite3.Connection) -> None:
    result = search_company(conn, "삼성전자")
    assert [c.corp_code for c in result] == ["00126380", "00999901"]
    assert all(c.match_type == "exact" for c in result)


def test_normalized_match(conn: sqlite3.Connection) -> None:
    result = search_company(conn, "한빛소프트")
    assert [c.corp_code for c in result] == ["00555501"]
    assert result[0].match_type == "normalized"
    kb = search_company(conn, "(주)kb금융지주")
    assert [c.corp_code for c in kb] == ["00688996"]


def test_prefix_single_listed_is_auto_picked(conn: sqlite3.Connection) -> None:
    result = search_company(conn, "KB금융")  # 'kb금융지주'가 검색어로 시작
    assert [c.corp_code for c in result] == ["00688996"]
    assert result[0].match_type == "prefix"
    assert pick_unique_candidate(result).corp_code == "00688996"  # type: ignore[union-attr]


def test_prefix_ignores_unlisted_when_one_listed(conn: sqlite3.Connection) -> None:
    result = search_company(conn, "한빛")  # 한빛소프트(상장) + 한빛소프트웨어(비상장)
    assert [c.corp_code for c in result] == ["00555501", "00555502"]
    assert pick_unique_candidate(result).corp_code == "00555501"  # type: ignore[union-attr]


def test_prefix_multiple_listed_is_not_auto_picked(conn: sqlite3.Connection) -> None:
    result = search_company(conn, "대한")
    assert {c.corp_code for c in result} == {"00777701", "00777702"}
    assert pick_unique_candidate(result) is None


def test_pick_unique_candidate_rules(conn: sqlite3.Connection) -> None:
    exact_multi = search_company(conn, "삼성전자")  # 정확 일치 2곳 중 상장사 1곳
    assert pick_unique_candidate(exact_multi).corp_code == "00126380"  # type: ignore[union-attr]
    assert pick_unique_candidate(search_company(conn, "한빛소프트")) is not None
    assert pick_unique_candidate([]) is None


def test_exact_multiple_without_single_listed_is_not_auto_picked(
    conn: sqlite3.Connection,
) -> None:
    conn.executemany(
        "INSERT INTO companies (corp_code, corp_name, stock_code) VALUES (?, ?, ?)",
        [
            ("1", "동명상사", None),
            ("2", "동명상사", None),
            ("3", "신흥물산", "333333"),
            ("4", "신흥물산", "444444"),
        ],
    )
    assert pick_unique_candidate(search_company(conn, "동명상사")) is None  # 상장사 0곳
    assert pick_unique_candidate(search_company(conn, "신흥물산")) is None  # 상장사 2곳


def test_normalized_multiple_with_single_listed_is_auto_picked(
    conn: sqlite3.Connection,
) -> None:
    conn.executemany(
        "INSERT INTO companies (corp_code, corp_name, stock_code) VALUES (?, ?, ?)",
        [("1", "(주)가나다", None), ("2", "가나다주식회사", "123456")],
    )
    result = search_company(conn, "가나다")
    assert all(c.match_type == "normalized" for c in result)
    assert pick_unique_candidate(result).corp_code == "2"  # type: ignore[union-attr]


def test_single_unlisted_exact_with_listed_prefix_shows_candidates(
    conn: sqlite3.Connection,
) -> None:
    conn.execute(
        "INSERT INTO companies (corp_code, corp_name, stock_code) VALUES ('1', '한빛', NULL)"
    )
    result = search_company(conn, "한빛")
    assert [(c.corp_code, c.match_type) for c in result] == [
        ("1", "exact"),
        ("00555501", "prefix"),  # 상장사만 덧붙고, 비상장 한빛소프트웨어는 제외
    ]
    assert pick_unique_candidate(result) is None


def test_single_unlisted_exact_without_listed_prefix_is_auto_picked(
    conn: sqlite3.Connection,
) -> None:
    result = search_company(conn, "한빛소프트웨어")  # 비상장 1곳, 접두 일치 상장사 없음
    assert [c.corp_code for c in result] == ["00555502"]
    assert pick_unique_candidate(result).corp_code == "00555502"  # type: ignore[union-attr]


def test_single_char_query_skips_prefix(conn: sqlite3.Connection) -> None:
    result = search_company(conn, "대")
    assert all(c.match_type != "prefix" for c in result)


def test_fuzzy_fallback_is_marked_and_never_auto_picked(conn: sqlite3.Connection) -> None:
    result = search_company(conn, "한빛소푸트")  # 오타: 접두 일치 없음, ratio 80
    assert [c.corp_code for c in result] == ["00555501"]
    assert result[0].match_type == "fuzzy" and result[0].score >= 80
    assert pick_unique_candidate(result) is None


def test_fuzzy_cutoff_excludes_below_80(conn: sqlite3.Connection) -> None:
    assert search_company(conn, "한빛소푸") == []  # 유사도 66.7


def test_fuzzy_excludes_names_of_two_chars_or_less(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO companies (corp_code, corp_name, stock_code) VALUES ('1', '삼성', '000001')"
    )
    # '삼성잔' vs '삼성' 은 ratio 80이지만 2글자 이름이라 제외된다
    assert all(c.corp_name != "삼성" for c in search_company(conn, "삼성잔"))


def test_search_is_deterministic(conn: sqlite3.Connection) -> None:
    runs = [
        [(c.corp_code, c.match_type, c.score) for c in search_company(conn, q)]
        for q in ("kb금융",) * 3
    ]
    assert runs[0] == runs[1] == runs[2]


def test_short_company_name_not_returned_by_fuzzy_for_longer_query(
    conn: sqlite3.Connection,
) -> None:
    # 예전 WRatio에서는 '융'이 'KB금융' 검색에 90점으로 섞였다
    assert all(c.corp_name != "융" for c in search_company(conn, "비케이금융"))


def test_empty_query(conn: sqlite3.Connection) -> None:
    assert search_company(conn, "  ") == []
