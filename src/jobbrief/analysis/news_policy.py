"""예전에 저장한 브리프·질문의 뉴스 파생분을 읽는 시점에 걸러낸다(파일은 바꾸지 않는다).

네이버 검색 API 특약이 검색 결과의 저장·캐시와 AI 입력을 금지한다. 지금은 뉴스를 AI에 넣는 코드가
없고, 이 모듈은 뉴스를 쓰던 때 저장한 파일이 다시 LLM에 들어가지 않게 하는 역할만 한다.
"""

from __future__ import annotations

from collections.abc import Sequence

from jobbrief.schemas.brief import JobBrief, KeyPoint, KeyPoints
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.interview import InterviewResult


def _cites_news(citations: Sequence[Citation]) -> bool:
    return any(c.source_type == "news" for c in citations)


def without_news(citations: Sequence[Citation]) -> list[Citation]:
    """LLM에 넣을 인용 목록에서 뉴스 인용을 뺀다."""
    return [c for c in citations if c.source_type != "news"]


def _remap(point: KeyPoint | None, index_map: dict[str, str]) -> KeyPoint | None:
    """빠진 뉴스 주제를 근거로 한 항목은 버리고, 남은 주제 번호는 새 번호로 바꾼다."""
    if point is None:
        return None
    if any(b.startswith("news:") and b not in index_map for b in point.basis):
        return None
    return point.model_copy(update={"basis": [index_map.get(b, b) for b in point.basis]})


def strip_news(brief: JobBrief) -> JobBrief:
    """저장된 브리프에서 뉴스를 근거로 한 주제와 핵심 요약 항목을 뺀다."""
    kept = []
    index_map: dict[str, str] = {}
    for number, topic in enumerate(brief.news.topics, start=1):
        if not _cites_news(topic.citations):
            kept.append(topic)
            index_map[f"news:{number}"] = f"news:{len(kept)}"
    if len(kept) == len(brief.news.topics):
        return brief
    points = brief.key_points
    if points is not None:
        points = KeyPoints(
            company=_remap(points.company, index_map),
            fit=_remap(points.fit, index_map),
            recent_issue=_remap(points.recent_issue, index_map),
        )
    news = brief.news.model_copy(update={"topics": kept})
    return brief.model_copy(
        update={
            "news": news,
            # 없던 칸을 채워 넣지 않는다(옛 브리프 구분에 쓴다)
            **({"key_points": points} if points is not None else {}),
            "data_availability": {
                **brief.data_availability,
                "news": bool(news.topics or news.disclosures),
            },
        }
    )


def strip_news_questions(result: InterviewResult) -> InterviewResult:
    """저장된 예상 질문에서 뉴스 기사를 근거로 만든 질문을 뺀다."""
    kept = [q for q in result.questions if not _cites_news(q.related.citations)]
    dropped = len(result.questions) - len(kept)
    if not dropped:
        return result
    note = f"뉴스 기사를 근거로 만든 저장 질문 {dropped}개를 제외했습니다."
    return result.model_copy(update={"questions": kept, "notes": [*result.notes, note]})
