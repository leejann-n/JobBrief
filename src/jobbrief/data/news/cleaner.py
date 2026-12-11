"""뉴스 정제: 태그·엔티티 제거 → 기간 → 노이즈 → 회사명 → 중복(같은 사건) 순으로 거른다."""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from pydantic import BaseModel
from rapidfuzz import fuzz, process

from jobbrief.data.dart.corp_codes import normalize_company_name
from jobbrief.schemas.news import CleanedNews, NewsItem

logger = logging.getLogger(__name__)

TITLE_SIMILARITY = 85.0
MIN_STEM_LEN = 3  # 접미사를 뗀 별칭이 이보다 짧으면 쓰지 않는다(오탐 방지)

# 주가 시황 기사 패턴(제목 기준). 호출부에서 다른 목록을 넘겨 바꿀 수 있다.
DEFAULT_NOISE_PATTERNS: tuple[str, ...] = (
    "특징주", "신고가", "신저가", "52주", "목표주가", "목표가", "장중", "장 초반", "마감",
    "코스피", "코스닥", "급등", "급락", "강세", "약세", "거래량", "순매수", "순매도", "시황",
    "증시", "테마주", "관련주", "수혜주", "투자의견", "매수 의견", "공매도", "종가",
)  # fmt: skip

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


class CleanStats(BaseModel):
    """정제 단계별 통계."""

    total: int = 0
    out_of_period: int = 0
    noise: int = 0
    name_missing: int = 0
    duplicates: int = 0
    final: int = 0


def clean_text(text: str) -> str:
    """HTML 태그(`<b>`)와 엔티티(`&quot;` 등)를 제거하고 공백을 정리한다."""
    return _WS_RE.sub(" ", html.unescape(_TAG_RE.sub("", text))).strip()


def normalize_alias(name: str) -> str:
    """이름 비교용 정규화: `(주)`·`주식회사`·공백 제거, 소문자."""
    return normalize_company_name(name)


def derive_aliases(names: Iterable[str]) -> list[str]:
    """이름과 그 접미사 제거형(…지주회사 → …지주 → …)을 모은다. 정규화된 중복 없는 목록."""
    out: dict[str, None] = {}
    for raw in names:
        name = normalize_alias(raw)
        if not name:
            continue
        out[name] = None
        stem = name[: -len("회사")] if name.endswith("지주회사") else name
        if stem != name and len(stem) >= MIN_STEM_LEN:
            out[stem] = None
        if stem.endswith("지주") and len(stem) - len("지주") >= MIN_STEM_LEN:
            out[stem[: -len("지주")]] = None
    return list(out)


def _link_key(url: str) -> str:
    """같은 기사 판별용: 쿼리·프래그먼트와 끝 슬래시를 뺀 URL."""
    parts = urlsplit(url.strip())
    return f"{parts.netloc.lower()}{parts.path.rstrip('/')}"


def _cleaned(item: NewsItem) -> NewsItem:
    return item.model_copy(
        update={"title": clean_text(item.title), "description": clean_text(item.description)}
    )


def clean_news(
    items: Sequence[NewsItem],
    *,
    aliases: Sequence[str],
    now: datetime,
    lookback_days: int,
    noise_patterns: Sequence[str] = DEFAULT_NOISE_PATTERNS,
    title_similarity: float = TITLE_SIMILARITY,
) -> tuple[list[CleanedNews], CleanStats]:
    """뉴스 목록을 정제한다. 결과는 최신순이고 같은 사건의 기사는 하나로 묶인다.

    - 기간: `now - lookback_days` 이전 기사 제외
    - 노이즈: 제목에 `noise_patterns` 중 하나가 있으면 제외
    - 회사명: `aliases`(정규화된 이름) 중 하나가 제목·요약에 없으면 제외
    - 중복: 같은 originallink(쿼리 제외) 또는 제목 유사도 ≥ `title_similarity`는 한 사건으로 묶고
      설명이 더 긴 기사를 남긴다. 묶인 기사 수는 `dup_count`.
    """
    stats = CleanStats(total=len(items))
    cutoff = now - timedelta(days=lookback_days)
    allowed = [normalize_alias(a) for a in aliases if a]
    kept: list[NewsItem] = []
    for raw in sorted(items, key=lambda i: i.pub_date, reverse=True):
        if raw.pub_date < cutoff:
            stats.out_of_period += 1
            continue
        item = _cleaned(raw)
        if any(p in item.title for p in noise_patterns):
            stats.noise += 1
            continue
        haystack = normalize_alias(f"{item.title} {item.description}")
        if allowed and not any(a in haystack for a in allowed):
            stats.name_missing += 1
            continue
        kept.append(item)

    groups: list[CleanedNews] = []
    link_index: dict[str, int] = {}
    titles: list[str] = []
    for item in kept:
        idx = link_index.get(_link_key(item.url)) if item.url else None
        if idx is None and titles:
            match = process.extractOne(
                item.title, titles, scorer=fuzz.ratio, score_cutoff=title_similarity
            )
            idx = match[2] if match else None
        if idx is None:
            groups.append(CleanedNews(item=item))
            titles.append(item.title)
            idx = len(groups) - 1
        else:
            stats.duplicates += 1
            group = groups[idx]
            group.dup_count += 1
            if len(item.description) > len(group.item.description):
                group.item = item
                titles[idx] = item.title
        if item.url:
            link_index.setdefault(_link_key(item.url), idx)
    stats.final = len(groups)
    logger.info(
        "뉴스 정제: 전체 %d → 기간 밖 %d, 노이즈 %d, 회사명 없음 %d, 중복 %d → 최종 %d",
        stats.total,
        stats.out_of_period,
        stats.noise,
        stats.name_missing,
        stats.duplicates,
        stats.final,
    )
    return groups, stats
