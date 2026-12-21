"""각주: 근거 ID·출처 제목을 출처로 바꾸고 번호를 매긴다. 1·2면과 마크다운이 같이 쓴다."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol, TypeVar

from jobbrief.analysis.risk import order_risks
from jobbrief.documents.context import COMPANY_TITLE
from jobbrief.graph.experience_names import name_experiences
from jobbrief.schemas.brief import GapItem, RiskItem
from jobbrief.schemas.citation import Citation, SourceNote
from jobbrief.schemas.company import CompanySnapshot
from jobbrief.schemas.news import DART_VIEWER_URL, NewsDigest

MAX_MARKS = 3  # 근거 하나에 붙이는 각주 수
SOURCE_LABEL = {"news": "뉴스", "disclosure": "공시", "business_report": "사업보고서"}
FS_LABEL = {"CFS": "연결", "OFS": "별도"}

T = TypeVar("T")


class BriefContent(Protocol):
    """근거를 찾는 데 필요한 내용. `JobBrief`와 화면용 `BriefView`가 모두 맞는다."""

    company: CompanySnapshot | None
    news: NewsDigest | None
    risks: list[RiskItem]
    business_direction: list[RiskItem]
    gaps: list[GapItem]


def citation_url(c: Citation) -> str | None:
    """인용의 링크. 공시·사업보고서 청크는 DART 뷰어(접수번호)."""
    if c.source_type == "news":  # 예전에 저장한 파일의 인용
        return c.ref if c.ref.startswith("http") else None
    rcept_no = c.ref.split(":", 1)[0]
    return DART_VIEWER_URL.format(rcept_no=rcept_no) if rcept_no.isdigit() else None


def citation_note(c: Citation) -> SourceNote:
    """인용 한 건을 각주로."""
    date = f" ({c.date})" if c.date else ""
    parts = c.ref.split(":")
    chunk = "-".join(parts[1:]) if c.source_type == "business_report" and parts[1:] else None
    return SourceNote(
        key=f"{c.source_type}:{c.ref}",
        label=f"[{SOURCE_LABEL[c.source_type]}] {c.title}{date}",
        url=citation_url(c),
        chunk=chunk,
    )


class Footnotes:
    """같은 출처는 같은 번호를 쓰는 각주 모음. `titles`를 주면 경험 ID를 제목으로 적는다."""

    def __init__(self, titles: Mapping[str, str] | None = None) -> None:
        self.items: list[SourceNote] = []
        self._numbers: dict[str, int] = {}
        self._titles = titles

    def add(self, notes: Sequence[SourceNote]) -> list[int]:
        """각주를 등록하고 번호를 돌려준다(겹치는 번호는 한 번만)."""
        numbers = []
        for note in notes:
            if note.key not in self._numbers:
                if self._titles is not None:
                    label = name_experiences(note.label, self._titles)
                    note = note.model_copy(update={"label": label})
                self.items.append(note)
                self._numbers[note.key] = len(self.items)
            numbers.append(self._numbers[note.key])
        return list(dict.fromkeys(numbers))


def marks(numbers: list[int]) -> str:
    """마크다운 각주 표시 `[^1][^2]`."""
    return "".join(f"[^{n}]" for n in numbers)


def footnote_lines(notes: Footnotes) -> list[str]:
    """마크다운 각주 정의 목록."""
    return [
        f"[^{i}]: {note.label}" + (f" — {note.url}" if note.url else "")
        for i, note in enumerate(notes.items, start=1)
    ]


def title_sources(content: BriefContent, title: str) -> list[SourceNote]:
    """회사 연결 포인트의 출처 제목(브리프 안 항목의 제목)을 각주로. 못 찾으면 빈 목록."""
    if title == COMPANY_TITLE:
        return basis_sources(content, "company") if content.company else []
    for item in [*content.risks, *content.business_direction]:
        if item.title == title:
            return [citation_note(c) for c in item.citations[:MAX_MARKS]]
    news = content.news
    if news is None:
        return []
    disclosures = [
        n
        for i, d in enumerate(news.disclosures, start=1)
        if d.report_nm == title
        for n in basis_sources(content, f"disc:{i}")
    ]
    if disclosures:
        return disclosures[:MAX_MARKS]
    for topic in news.topics:  # 예전에 저장한 브리프의 공시 요약
        if topic.headline == title:
            return [citation_note(c) for c in topic.citations[:MAX_MARKS]]
    return []


def question_note(question_id: str, *, from_posting: bool) -> SourceNote:
    """자소서 문항 자체를 가리키는 각주."""
    origin = "공고 원문" if from_posting else "직접 입력"
    return SourceNote(key=f"question:{question_id}", label=f"{origin} · 자소서 문항 {question_id}")


def experience_note(experience_id: str) -> SourceNote:
    """내 경험 DB 항목을 가리키는 각주."""
    return SourceNote(key=f"experience:{experience_id}", label=f"내 경험 DB {experience_id}")


def _nth(items: Sequence[T], key: str) -> T | None:
    """1부터 세는 번호의 항목. 범위를 벗어나면 None."""
    if not key.isdigit() or not 1 <= int(key) <= len(items):
        return None
    return items[int(key) - 1]


def _company_sources(company: CompanySnapshot | None) -> list[SourceNote]:
    if company is None:
        return []
    notes = [citation_note(c) for c in company.overview_citations[: MAX_MARKS - 1]]
    if company.financials:
        years = [f.year for f in company.financials]
        basis = FS_LABEL.get(company.fs_basis or "", "")
        label = f"DART 사업보고서 {basis}재무제표 ({min(years)}~{max(years)}년)"
        notes.append(SourceNote(key="financials", label=label))
    return notes or [SourceNote(key="profile", label="DART 기업개황")]


def _gap_source(gap: GapItem) -> SourceNote:
    ids = ", ".join(gap.evidence_experience_ids)
    found = f"내 경험 DB {ids}" if ids else "내 경험 DB에 근거 없음"
    return SourceNote(key=f"gap:{gap.requirement}", label=f"{found} · 「{gap.requirement}」 비교")


def basis_sources(content: BriefContent, basis: str) -> list[SourceNote]:
    """근거 ID(company, disc:1, risk:2, gap:Python …)의 출처. 못 찾으면 빈 목록."""
    kind, _, key = basis.partition(":")
    news = content.news
    if basis == "company":
        return _company_sources(content.company)
    if kind == "disc" and news and (d := _nth(news.disclosures, key)):
        return [
            SourceNote(
                key=f"disclosure:{d.rcept_no}",
                label=f"[공시] {d.report_nm} ({d.rcept_date})",
                url=d.url,
            )
        ]
    if kind == "news" and news and (topic := _nth(news.topics, key)):  # 예전에 저장한 브리프
        return [citation_note(c) for c in topic.citations[:MAX_MARKS]]
    if kind == "risk":
        items = order_risks(content.risks)
    elif kind == "dir":
        items = content.business_direction
    elif kind == "gap":
        return [_gap_source(g) for g in content.gaps if g.requirement == key][:1]
    else:
        return []
    item = _nth(items, key)
    return [citation_note(c) for c in item.citations[:MAX_MARKS]] if item else []
