"""뉴스 정제(태그·엔티티, 기간, 노이즈, 회사명, 중복) 테스트."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from jobbrief.data.news.cleaner import clean_news, clean_text, derive_aliases
from jobbrief.schemas.news import NewsItem

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=KST)


def _item(title: str, desc: str = "", days_ago: float = 1, link: str = "") -> NewsItem:
    return NewsItem(
        title=title,
        description=desc,
        link="https://n.news.naver.com/x",
        originallink=link or f"https://media.test/{abs(hash(title))}",
        pub_date=NOW - timedelta(days=days_ago),
    )


def _run(items, aliases=("삼성전자",), **kw):
    return clean_news(items, aliases=aliases, now=NOW, lookback_days=kw.pop("lookback", 60), **kw)


def test_clean_text_strips_tags_and_entities() -> None:
    assert clean_text("<b>삼성전자</b>, &quot;AI&quot; &amp; 반도체") == '삼성전자, "AI" & 반도체'


def test_tags_removed_in_output() -> None:
    out, _ = _run([_item("<b>삼성전자</b> 신사업 발표", "&quot;투자&quot; 확대")])
    assert out[0].item.title == "삼성전자 신사업 발표"
    assert out[0].item.description == '"투자" 확대'


def test_lookback_filter() -> None:
    out, stats = _run([_item("삼성전자 최근", days_ago=5), _item("삼성전자 옛날", days_ago=90)])
    assert [c.item.title for c in out] == ["삼성전자 최근"]
    assert stats.out_of_period == 1


def test_noise_filter_title_only() -> None:
    items = [
        _item("[특징주] 삼성전자 52주 신고가"),
        _item("삼성전자 신공장 투자 발표", "코스피 시장에서도 주목"),  # 요약의 패턴은 무시
    ]
    out, stats = _run(items)
    assert [c.item.title for c in out] == ["삼성전자 신공장 투자 발표"]
    assert stats.noise == 1


def test_noise_patterns_configurable() -> None:
    out, _ = _run([_item("삼성전자 목표주가 상향")], noise_patterns=("특징주",))
    assert len(out) == 1


def test_company_name_required_in_title_or_description() -> None:
    items = [_item("반도체 업황 전망", "삼성전자도 수혜"), _item("다른 회사 소식", "무관")]
    out, stats = _run(items)
    assert len(out) == 1
    assert stats.name_missing == 1


def test_alias_allows_short_name() -> None:
    aliases = derive_aliases(["(주)KB금융지주", "KB금융"])
    assert "kb금융" in aliases
    out, _ = _run([_item("KB금융 순이익 증가")], aliases=aliases)
    assert len(out) == 1


def test_derive_aliases_shinhan_suffixes() -> None:
    al = derive_aliases(["(주)신한금융지주회사", "신한지주"])
    assert {"신한금융지주회사", "신한금융지주", "신한금융", "신한지주"} <= set(al)


def test_derive_aliases_skips_too_short_stem() -> None:
    assert "삼성" not in derive_aliases(["삼성지주"])


def test_dedup_same_originallink_ignoring_query() -> None:
    a = _item("삼성전자 투자 확대 A", link="https://m.test/a?input=1")
    b = _item("삼성전자 완전히 다른 제목", link="https://m.test/a?input=2")
    out, stats = _run([a, b])
    assert len(out) == 1 and out[0].dup_count == 2
    assert stats.duplicates == 1


def test_dedup_similar_title_keeps_longer_description() -> None:
    a = _item("삼성전자, 평택 공장 투자 확대 발표", "짧다", days_ago=1)
    b = _item("삼성전자 평택 공장 투자 확대 발표", "설명이 훨씬 더 길게 들어 있다", days_ago=2)
    out, _ = _run([a, b])
    assert len(out) == 1
    assert out[0].item.description.startswith("설명이 훨씬")
    assert out[0].dup_count == 2


def test_distinct_titles_kept_and_sorted_latest_first() -> None:
    out, stats = _run(
        [_item("삼성전자 노조 갈등", days_ago=3), _item("삼성전자 신사업", days_ago=1)]
    )
    assert [c.item.title for c in out] == ["삼성전자 신사업", "삼성전자 노조 갈등"]
    assert stats.total == 2 and stats.final == 2
