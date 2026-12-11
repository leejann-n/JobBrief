"""회사의 최근 공시·뉴스를 주제별로 요약해 출력한다("요즘 이 회사는")."""

from __future__ import annotations

import argparse
import logging

from jobbrief.analysis.news import build_news_digest
from jobbrief.config import ensure_dirs, get_settings
from jobbrief.data.dart.client import DartClient
from jobbrief.data.dart.corp_codes import load_corp_codes, pick_unique_candidate, search_company
from jobbrief.data.news.client import NaverNewsClient
from jobbrief.db.connection import connect
from jobbrief.llm.client import AnthropicClient
from jobbrief.logging_setup import setup_logging
from jobbrief.schemas.citation import Citation

logger = logging.getLogger("news_digest")


def _resolve_corp_code(corp: str, client: DartClient) -> str | None:
    """회사명으로 고유번호를 찾는다. 없거나 후보가 여럿이면 None(뉴스만 사용)."""
    conn = connect()
    try:
        if conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0] == 0:
            load_corp_codes(client, conn)
        candidates = search_company(conn, corp)
    finally:
        conn.close()
    chosen = pick_unique_candidate(candidates)
    if chosen is None:
        logger.warning(
            "'%s' 후보 %d개: 공시 없이 뉴스만 사용합니다(--corp-code로 지정 가능)",
            corp,
            len(candidates),
        )
        return None
    logger.info("자동 선택: %s (%s)", chosen.corp_name, chosen.match_type)
    return chosen.corp_code


def _link(c: Citation) -> str:
    if c.source_type == "disclosure":
        return f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={c.ref}"
    return c.ref


def main() -> None:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corp", required=True, help="회사명")
    parser.add_argument("--corp-code", help="DART 고유번호(지정하면 검색 생략)")
    parser.add_argument("--days", type=int, help="조회 기간(일). 기본 NEWS_LOOKBACK_DAYS")
    parser.add_argument("--job-title", help="지원 직무(선택)")
    parser.add_argument("--alias", action="append", default=[], help="추가 허용 회사명(반복 가능)")
    parser.add_argument("--no-dart", action="store_true", help="공시를 쓰지 않고 뉴스만")
    args = parser.parse_args()

    setup_logging()
    ensure_dirs(get_settings())
    with DartClient() as dart, NaverNewsClient() as news:
        corp_code = None
        if not args.no_dart:
            corp_code = args.corp_code or _resolve_corp_code(args.corp, dart)
        llm = AnthropicClient()
        digest = build_news_digest(
            args.corp,
            corp_code,
            llm=llm,
            news_client=news,
            dart_client=dart,
            days=args.days or get_settings().news_lookback_days,
            job_title=args.job_title,
            aliases=args.alias,
        )
    topics = digest.topics
    if not topics:
        print("요약할 최근 기사·공시가 없습니다.")
        return
    print(f"\n=== {args.corp}: 요즘 이 회사는 ({len(topics)}개 주제) ===")
    if digest.covered_days is not None:
        print(
            f"뉴스 기준: {digest.news_from} ~ {digest.news_to} "
            f"(최근 {digest.covered_days}일, 요청 {digest.requested_days}일, "
            f"기사 {digest.news_count}건)"
        )
    for i, t in enumerate(topics, start=1):
        print(f"\n[{i}] ({t.category}) {t.headline}")
        print(f"    {t.summary}")
        for c in t.citations:
            print(f"    - [{c.source_type}] {c.date} {c.title[:60]}\n      {_link(c)}")
    print(f"\nLLM 토큰: in={llm.usage.input_tokens} out={llm.usage.output_tokens}")


if __name__ == "__main__":
    main()
