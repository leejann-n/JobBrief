"""고유번호(corpCode.xml) 적재와 회사명 검색."""

from __future__ import annotations

import io
import logging
import re
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Iterator
from datetime import datetime

from rapidfuzz import fuzz, process

from jobbrief.data.dart.client import DartClient
from jobbrief.schemas.company import CompanyCandidate

logger = logging.getLogger(__name__)

_CORP_SUFFIX_RE = re.compile(r"\(주\)|㈜|주식회사|\s+")
FUZZY_LIMIT = 5
FUZZY_CUTOFF = 80.0  # 80점 미만 제외
FUZZY_MIN_NAME_LEN = 2  # 정규화 이름이 이 길이 이하인 후보는 유사도 검색에서 제외
PREFIX_MIN_QUERY_LEN = 2  # 한 글자 검색어는 접두 일치 단계를 건너뛴다
PREFIX_SCORE = 95.0
PREFIX_LIMIT = 20


def normalize_company_name(name: str) -> str:
    """'(주)'·'㈜'·'주식회사'·공백을 제거하고 소문자로 맞춘다."""
    return _CORP_SUFFIX_RE.sub("", name).lower()


def parse_corp_codes_zip(data: bytes) -> Iterator[dict[str, str | None]]:
    """corpCode ZIP(안에 XML 1개)을 스트리밍 파싱한다. 빈 종목코드는 None."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        xml_name = next(n for n in zf.namelist() if n.lower().endswith(".xml"))
        with zf.open(xml_name) as fh:
            for _, elem in ET.iterparse(fh, events=("end",)):
                if elem.tag != "list":
                    continue
                yield {
                    "corp_code": (elem.findtext("corp_code") or "").strip(),
                    "corp_name": (elem.findtext("corp_name") or "").strip(),
                    "corp_name_eng": (elem.findtext("corp_eng_name") or "").strip() or None,
                    "stock_code": (elem.findtext("stock_code") or "").strip() or None,
                }
                elem.clear()


def load_corp_codes(client: DartClient, conn: sqlite3.Connection) -> int:
    """고유번호 목록을 내려받아 `companies`에 기본 정보만 upsert한다. 적재 건수를 반환."""
    now = datetime.now().isoformat(timespec="seconds")
    rows = [
        (r["corp_code"], r["corp_name"], r["corp_name_eng"], r["stock_code"], now)
        for r in parse_corp_codes_zip(client.corp_codes())
        if r["corp_code"]
    ]
    with conn:
        conn.executemany(
            """
            INSERT INTO companies (corp_code, corp_name, corp_name_eng, stock_code, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(corp_code) DO UPDATE SET
              corp_name = excluded.corp_name,
              corp_name_eng = excluded.corp_name_eng,
              stock_code = excluded.stock_code
            """,
            rows,
        )
    logger.info("고유번호 %d건 적재", len(rows))
    return len(rows)


def _candidate(row: sqlite3.Row | tuple, score: float, match_type: str) -> CompanyCandidate:
    return CompanyCandidate(
        corp_code=row[0],
        corp_name=row[1],
        stock_code=row[2] or None,
        score=score,
        match_type=match_type,  # type: ignore[arg-type]
    )


def _listed_first(cands: list[CompanyCandidate]) -> list[CompanyCandidate]:
    """점수 내림차순, 같은 점수에서는 상장사 우선."""
    return sorted(cands, key=lambda c: (-c.score, not c.is_listed, c.corp_name))


def _with_listed_prefix(
    found: list[CompanyCandidate], prefix_candidates: Callable[[], list[CompanyCandidate]]
) -> list[CompanyCandidate]:
    """정확/정규화 일치 결과를 정렬한다.

    일치가 비상장사 1곳뿐이면 접두 일치 단계의 상장사도 후보에 덧붙인다
    (사용자가 상장사를 의도했을 수 있어 자동 선택하지 않고 목록을 보여주기 위함).
    """
    ordered = _listed_first(found)
    if len(ordered) != 1 or ordered[0].is_listed:
        return ordered
    listed_prefix = [
        c for c in prefix_candidates() if c.is_listed and c.corp_code != ordered[0].corp_code
    ]
    return ordered + _listed_first(listed_prefix)[:PREFIX_LIMIT]


def search_company(conn: sqlite3.Connection, name: str) -> list[CompanyCandidate]:
    """회사명 검색: 정확 → 정규화 일치 → 정규화명이 검색어로 시작 → 유사도 상위 5개. 상장사 우선."""
    query = name.strip()
    if not query:
        return []
    rows = conn.execute("SELECT corp_code, corp_name, stock_code FROM companies").fetchall()
    norm_query = normalize_company_name(query)
    names = [normalize_company_name(r[1] or "") for r in rows]

    def prefix_candidates() -> list[CompanyCandidate]:
        if len(norm_query) < PREFIX_MIN_QUERY_LEN:
            return []
        return [
            _candidate(r, PREFIX_SCORE, "prefix")
            for r, n in zip(rows, names, strict=True)
            if n.startswith(norm_query)
        ]

    exact = [_candidate(r, 100.0, "exact") for r in rows if r[1] == query]
    if exact:
        return _with_listed_prefix(exact, prefix_candidates)

    normalized = [
        _candidate(r, 100.0, "normalized")
        for r, n in zip(rows, names, strict=True)
        if n == norm_query
    ]
    if normalized:
        return _with_listed_prefix(normalized, prefix_candidates)

    prefix = prefix_candidates()
    if prefix:
        return _listed_first(prefix)[:PREFIX_LIMIT]

    # 유사도: 전체 문자열 비교(ratio). WRatio는 길이가 다르면 부분 일치(partial)로 점수를 올려
    # 짧은 이름("융")이 높은 점수를 받는다. 정규화 이름 2글자 이하 후보는 아예 제외한다.
    eligible = [i for i, n in enumerate(names) if len(n) > FUZZY_MIN_NAME_LEN]
    hits = process.extract(
        norm_query,
        [names[i] for i in eligible],
        scorer=fuzz.ratio,
        limit=20,
        score_cutoff=FUZZY_CUTOFF,
    )
    fuzzy = [_candidate(rows[eligible[idx]], round(score, 1), "fuzzy") for _, score, idx in hits]
    return _listed_first(fuzzy)[:FUZZY_LIMIT]


def pick_unique_candidate(candidates: list[CompanyCandidate]) -> CompanyCandidate | None:
    """자동 선택해도 되는 후보를 고른다. 없으면 None(사용자가 선택).

    - 정확/정규화 일치: 1곳이거나, 2곳 이상이어도 상장사가 정확히 1곳일 때.
      단, 접두 일치 상장사 후보가 함께 있으면(비상장 1곳 일치) 자동 선택하지 않는다
    - 접두 일치: 그중 상장사가 정확히 1곳일 때
    - 유사도(fuzzy): 자동 선택하지 않는다
    """
    if not candidates:
        return None
    kind = candidates[0].match_type
    if kind in ("exact", "normalized"):
        matched = [c for c in candidates if c.match_type == kind]
        if len(matched) != len(candidates):
            return None
        if len(matched) == 1:
            return matched[0]
        listed = [c for c in matched if c.is_listed]
        return listed[0] if len(listed) == 1 else None
    if kind == "prefix":
        listed = [c for c in candidates if c.is_listed]
        return listed[0] if len(listed) == 1 else None
    return None
