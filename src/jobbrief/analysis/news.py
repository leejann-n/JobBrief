"""요즘 이 회사는: 최근 공시(DART) + 뉴스(네이버)를 모아 거르고 주제별로 요약한다.

LLM은 주제별 요약과 근거 항목 ID(n1…, d1…)만 돌려주고, 인용은 코드가 만든다.
존재하지 않는 ID와 근거 없는 주제는 제거한다.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import BaseModel, Field, field_validator

from jobbrief.analysis.amounts import humanize_amounts
from jobbrief.analysis.disclosures import fetch_recent_disclosures
from jobbrief.data.dart.client import DartClient
from jobbrief.data.news.cleaner import (
    DEFAULT_NOISE_PATTERNS,
    clean_news,
    derive_aliases,
)
from jobbrief.data.news.client import NaverNewsClient
from jobbrief.llm.client import LLMClient
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.news import CleanedNews, DisclosureItem, NewsDigest, NewsItem, NewsTopic

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
TOPIC_KEYWORDS: tuple[str, ...] = (
    "실적", "투자", "인수", "신사업", "채용", "노조", "소송", "규제", "사고",
)  # fmt: skip
BASE_PAGES = 2  # 회사명만으로 검색할 최신순 페이지 수
MAX_NEWS_FOR_LLM = 30
MAX_TOPICS = 6
DIGEST_MAX_TOKENS = 8192  # 4096에서는 모델 내부 추론에 밀려 JSON이 잘리는 경우가 있었다
SNIPPET_CHARS = 200
_CATEGORIES = {"business", "finance", "people_org", "risk_issue", "esg", "other"}
_DASH = "미지정"


class _RawTopic(BaseModel):
    category: str = "other"
    headline: str = ""
    summary: str = ""
    item_ids: list[str] = Field(default_factory=list)

    @field_validator("category")
    @classmethod
    def _known_category(cls, value: str) -> str:
        return value if value in _CATEGORIES else "other"


class _DigestResponse(BaseModel):
    # 필수 필드: 잘린 JSON에서 내부 객체만 파싱돼 "주제 0개"로 통과하는 것을 막는다.
    topics: list[_RawTopic]


def company_aliases(
    company_name: str,
    corp_code: str | None = None,
    dart_client: DartClient | None = None,
    extra: Sequence[str] = (),
) -> list[str]:
    """기사에서 회사를 가리키는 이름들(정규화·접미사 제거형 포함).

    검색어 + DART 정식명(`corp_name`) + 종목명(`stock_name`) + 추가 별칭.
    """
    names = [company_name, *extra]
    if corp_code and dart_client is not None:
        profile = dart_client.company(corp_code)
        if profile:
            names += [str(profile.get("corp_name", "")), str(profile.get("stock_name", ""))]
    return derive_aliases(names)


def collect_news(client: NaverNewsClient, company_name: str) -> list[NewsItem]:
    """회사명 검색(최신순 2페이지 + 정확도순 1페이지)과 주제어 검색(정확도순 1페이지)을 합친다.

    회사명만으로는 대기업의 최신순 1,000건도 하루~며칠치라서 주제어 쿼리로 기간을 넓힌다.
    """
    items: list[NewsItem] = []
    for page in range(BASE_PAGES):
        items += client.search(company_name, start=1 + 100 * page, sort="date")
    items += client.search(company_name, sort="sim")
    for keyword in TOPIC_KEYWORDS:
        # 정확도순: 최신순은 대기업에서 며칠치로 몰린다(삼성전자 4일 → 30일로 확장)
        items += client.search(f"{company_name} {keyword}", sort="sim")
    return items


def select_for_llm(cleaned: list[CleanedNews], limit: int = MAX_NEWS_FOR_LLM) -> list[CleanedNews]:
    """여러 매체가 다룬 사건(dup_count 큰 순) → 최신순으로 limit건. 결과는 최신순."""
    ranked = sorted(cleaned, key=lambda c: (-c.dup_count, -c.item.pub_date.timestamp()))
    return sorted(ranked[:limit], key=lambda c: c.item.pub_date, reverse=True)


def _one_line(text: str, limit: int = SNIPPET_CHARS) -> str:
    return " ".join(text.replace("|", "/").split())[:limit]


def format_news_lines(news: Sequence[CleanedNews]) -> str:
    """`[n1] 2026-12-09 | 제목 | 요약` 형식. 비어 있으면 '(없음)'."""
    if not news:
        return "(없음)"
    return "\n".join(
        f"[n{i}] {c.item.pub_date:%Y-%m-%d} | {_one_line(c.item.title)} | "
        f"{_one_line(c.item.description)}"
        for i, c in enumerate(news, start=1)
    )


def format_disclosure_lines(disclosures: Sequence[DisclosureItem]) -> str:
    """`[d1] 2026-12-09 | 공시 제목 | 제출인`. 비어 있으면 '(없음)'."""
    if not disclosures:
        return "(없음)"
    return "\n".join(
        f"[d{i}] {d.rcept_date:%Y-%m-%d} | {_one_line(d.report_nm)} | {d.filer}"
        for i, d in enumerate(disclosures, start=1)
    )


def _citations_for(
    item_ids: Sequence[str],
    news: Sequence[CleanedNews],
    disclosures: Sequence[DisclosureItem],
) -> list[Citation]:
    """ID를 Citation으로 바꾼다. 존재하지 않는 ID·중복은 버린다."""
    news_by_id = {f"n{i}": c.item for i, c in enumerate(news, start=1)}
    disc_by_id = {f"d{i}": d for i, d in enumerate(disclosures, start=1)}
    out: list[Citation] = []
    seen: set[str] = set()
    for raw in item_ids:
        item_id = str(raw).strip().lower()
        if item_id in seen:
            continue
        if item_id in news_by_id:
            n = news_by_id[item_id]
            out.append(
                Citation(
                    source_type="news",
                    title=n.title,
                    ref=n.url,
                    date=f"{n.pub_date.astimezone(KST):%Y-%m-%d}",
                    snippet=n.description[:SNIPPET_CHARS] or None,
                )
            )
        elif item_id in disc_by_id:
            d = disc_by_id[item_id]
            out.append(
                Citation(
                    source_type="disclosure",
                    title=d.report_nm,
                    ref=d.rcept_no,
                    date=d.rcept_date.isoformat(),
                )
            )
        else:
            logger.warning("LLM이 존재하지 않는 근거 ID를 냈습니다: %r", raw)
            continue
        seen.add(item_id)
    return out


def topics_from_response(
    response: _DigestResponse,
    news: Sequence[CleanedNews],
    disclosures: Sequence[DisclosureItem],
) -> list[NewsTopic]:
    """LLM 응답을 검증된 NewsTopic으로 바꾼다(없는 ID 제거, 근거 없는 주제 제거, 최대 6개)."""
    topics: list[NewsTopic] = []
    dropped = 0
    for raw in response.topics:
        citations = _citations_for(raw.item_ids, news, disclosures)
        if not citations or not raw.headline.strip() or not raw.summary.strip():
            dropped += 1
            continue
        topics.append(
            NewsTopic(
                category=raw.category,  # type: ignore[arg-type]
                headline=humanize_amounts(raw.headline.strip()),
                summary=humanize_amounts(raw.summary.strip()),
                citations=citations,
            )
        )
    if dropped:
        logger.warning("근거가 없거나 비어 있는 주제 %d개를 제거했습니다", dropped)
    return topics[:MAX_TOPICS]


def _coverage(cleaned: Sequence[CleanedNews], days: int) -> NewsDigest:
    """정제된 전체 기사의 실제 기간(가장 오래된 ~ 최신, KST 날짜)을 담은 빈 다이제스트."""
    digest = NewsDigest(requested_days=days, news_count=len(cleaned))
    if cleaned:
        dates = [c.item.pub_date.astimezone(KST).date() for c in cleaned]
        digest.news_from, digest.news_to = min(dates), max(dates)
        logger.info(
            "기사 커버리지: %s ~ %s (요청 %d일 중 %d일치)",
            digest.news_from,
            digest.news_to,
            days,
            digest.covered_days,
        )
    return digest


def build_news_digest(
    company_name: str,
    corp_code: str | None = None,
    *,
    llm: LLMClient,
    news_client: NaverNewsClient,
    dart_client: DartClient | None = None,
    days: int | None = None,
    job_title: str | None = None,
    aliases: Sequence[str] = (),
    noise_patterns: Sequence[str] = DEFAULT_NOISE_PATTERNS,
    now: datetime | None = None,
    **_: Any,
) -> NewsDigest:
    """최근 공시와 뉴스를 주제별로 요약한다. 기사·공시가 하나도 없으면 주제가 빈 결과.

    반환값에 실제 뉴스 커버 기간(`news_from`~`news_to`)이 들어 있다.

    corp_code(또는 dart_client)가 없으면 공시 없이 뉴스만 쓴다(비상장 등).
    """
    if days is None:
        from jobbrief.config import get_settings

        days = get_settings().news_lookback_days
    now = now or datetime.now(KST)

    names = company_aliases(company_name, corp_code, dart_client, aliases)
    raw_news = collect_news(news_client, company_name)
    cleaned, _stats = clean_news(
        raw_news, aliases=names, now=now, lookback_days=days, noise_patterns=noise_patterns
    )
    news = select_for_llm(cleaned)
    digest = _coverage(cleaned, days)

    disclosures: list[DisclosureItem] = []
    if corp_code and dart_client is not None:
        disclosures = fetch_recent_disclosures(dart_client, corp_code, days, today=now.date())

    if not news and not disclosures:
        logger.warning("요약할 기사·공시가 없습니다: %s", company_name)
        return digest

    prompt = load_prompt(
        "analysis/news_digest.md",
        company_name=company_name,
        days=days,
        job_title=job_title or _DASH,
        disclosures_list=format_disclosure_lines(disclosures),
        news_list=format_news_lines(news),
    )
    response = llm.complete_json(
        prompt.system, prompt.user, _DigestResponse, max_tokens=DIGEST_MAX_TOKENS
    )
    digest.topics = topics_from_response(response, news, disclosures)
    return digest
