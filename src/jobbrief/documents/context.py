"""서류 준비 프롬프트에 넣을 브리프 맥락을 코드로 조립한다(LLM 호출 없음)."""

from __future__ import annotations

import json

from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.documents import QuestionInterpretation
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.posting import EssayQuestion

NO_CONTEXT = "(회사 정보 없음)"
COMPANY_TITLE = "회사 개요"  # 회사 요약을 가리키는 출처 제목


def build_brief_summary(brief: JobBrief) -> tuple[str, set[str]]:
    """회사 브리프 요약 텍스트와, 그 안에서 출처로 쓸 수 있는 제목 집합."""
    lines: list[str] = []
    titles: set[str] = set()
    c = brief.company
    if c.available and (c.business_overview or c.summary):
        lines.append(f"[{COMPANY_TITLE}] {c.business_overview} {c.summary}".strip())
        titles.add(COMPANY_TITLE)
    for item in brief.risks:
        lines.append(f"[리스크: {item.title}] {item.description}")
        titles.add(item.title)
    for item in brief.business_direction:
        lines.append(f"[사업 방향: {item.title}] {item.description}")
        titles.add(item.title)
    # 공시는 제목만 있어 사업보고서 항목 뒤에 둔다.
    for disclosure in brief.news.disclosures:
        lines.append(f"[공시 제목] {disclosure.rcept_date} {disclosure.report_nm}")
        titles.add(disclosure.report_nm)
    for topic in brief.news.topics:  # 예전에 저장한 브리프의 공시 요약
        lines.append(f"[공시: {topic.headline}] {topic.summary}")
        titles.add(topic.headline)
    if brief.posting.keywords:
        lines.append("공고 핵심 키워드: " + ", ".join(brief.posting.keywords))
    return ("\n".join(lines) or NO_CONTEXT), titles


def hooks_text(interpretation: QuestionInterpretation) -> str:
    """개요 설계 프롬프트용 회사 연결 포인트 목록."""
    if not interpretation.company_hooks:
        return "(없음)"
    return "\n".join(f"- {h.hook} (출처: {h.source_title})" for h in interpretation.company_hooks)


def experiences_json(experiences: list[Experience]) -> str:
    """경험 목록 JSON(원문 발췌 제외)."""
    return json.dumps(
        [e.model_dump(exclude={"source_excerpt"}) for e in experiences], ensure_ascii=False
    )


def questions_json(questions: list[EssayQuestion]) -> str:
    """문항 목록 JSON."""
    return json.dumps([q.model_dump() for q in questions], ensure_ascii=False)
