"""1면 각주 번호: 머리기사 → 해설 → 칼럼 순서로 한 벌의 번호를 매긴다(위젯 없음)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from html import escape

from jobbrief.analysis.risk import order_risks
from jobbrief.graph.footnotes import MAX_MARKS, Footnotes, basis_sources, citation_note
from jobbrief.schemas.brief import RiskItem
from jobbrief.schemas.citation import SourceNote
from jobbrief.ui.runner import BriefView

VISIBLE_ITEMS = 2  # 해설 단에서 바로 보이는 리스크·사업 방향 수(각각). 나머지는 접기
# (KeyPoints 필드, 꼬리표, 비었을 때 이유). 꼬리표는 자리마다 고정이다
SLOTS = (
    ("company", "자소서에 쓰기", "회사 정보가 없습니다."),
    ("recent_issue", "면접 대비", "근거가 되는 리스크·사업 방향·공시가 없습니다."),
    ("fit", "보완할 점", "갭 분석 결과가 없습니다."),
)


@dataclass
class PageNotes:
    """자리별 각주 번호와 출처 목록."""

    headline: list[list[int]]  # SLOTS 순서
    risks: list[list[int]]  # visible_items의 리스크 순서
    directions: list[list[int]]
    gap: list[int]
    notes: Footnotes


def evidence_ids(view: BriefView) -> list[str]:
    """갭 판정이 근거로 든 경험 id(나온 순서, 중복 없이)."""
    return list(dict.fromkeys(i for g in view.gaps for i in g.evidence_experience_ids))


def visible_items(view: BriefView) -> tuple[list[RiskItem], list[RiskItem]]:
    """해설 단에 바로 보이는 (리스크, 사업 방향). 아직 없으면 빈 목록."""
    if not view.ready("risks") or not view.risk_available:
        return [], []
    return order_risks(view.risks)[:VISIBLE_ITEMS], view.business_direction[:VISIBLE_ITEMS]


def page_notes(view: BriefView, titles: Mapping[str, str] | None = None) -> PageNotes:
    """지금 뷰에서 1면에 붙일 각주. `titles`는 출처 목록에 적을 경험 제목."""
    notes = Footnotes(titles)
    headline = []
    for field, _, _ in SLOTS:
        point = getattr(view.key_points, field, None) if view.ready("key") else None
        sources = [n for b in point.basis for n in basis_sources(view, b)] if point else []
        headline.append(notes.add(sources))

    def cite(items: Sequence[RiskItem]) -> list[list[int]]:
        return [notes.add([citation_note(c) for c in i.citations[:MAX_MARKS]]) for i in items]

    risks, directions = visible_items(view)
    risk_numbers, direction_numbers = cite(risks), cite(directions)
    ids = evidence_ids(view) if view.ready("gap") else []
    gap = []
    if ids:
        gap = notes.add([SourceNote(key="experiences", label=f"내 경험 DB {', '.join(ids)}")])
    return PageNotes(headline, risk_numbers, direction_numbers, gap, notes)


def sup_html(numbers: list[int], prefix: str = "jb-fn") -> str:
    """각주 번호 위첨자. 누르면 하단 출처로 이동한다. `prefix`는 면마다 다르다."""
    links = ",".join(f'<a href="#{prefix}{n}">{n}</a>' for n in numbers)
    return f'<sup class="jb-sup">{links}</sup>' if links else ""


def _source_html(number: int, note: SourceNote, prefix: str) -> str:
    link = ""
    if note.url:
        link = f' · <a href="{escape(note.url)}" target="_blank" rel="noopener">원문 보기</a>'
    return f'<li id="{prefix}{number}"><b>{number}</b> {escape(note.label)}{link}</li>'


def sources_html(notes: Sequence[SourceNote], prefix: str = "jb-fn") -> str:
    """지면 하단의 출처 목록. 각주가 없으면 빈 문자열."""
    if not notes:
        return ""
    items = "".join(_source_html(i, n, prefix) for i, n in enumerate(notes, start=1))
    return f'<div class="jb-sources"><p>출처</p><ol>{items}</ol></div>'
