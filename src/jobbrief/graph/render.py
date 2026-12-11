"""JobBrief → 마크다운. PRD 4장 섹션 순서, 인용은 각주 링크."""

from __future__ import annotations

from jobbrief.analysis.company import format_financials_table
from jobbrief.schemas.brief import JobBrief, RiskItem
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.news import DART_VIEWER_URL

STRENGTH_LABEL = {"strong": "강함", "partial": "부분", "none": "없음"}
NO_DATA = "데이터 없음"
MAX_MARKS = 3  # 항목당 보여줄 각주 수. 나머지는 "외 N건"으로 줄인다


def citation_url(c: Citation) -> str | None:
    """인용의 링크. 뉴스는 원문 URL, 공시·사업보고서 청크는 DART 뷰어(접수번호)."""
    if c.source_type == "news":
        return c.ref if c.ref.startswith("http") else None
    rcept_no = c.ref.split(":", 1)[0]
    return DART_VIEWER_URL.format(rcept_no=rcept_no) if rcept_no.isdigit() else None


class _Footnotes:
    """같은 출처는 같은 번호를 쓰는 각주 모음."""

    def __init__(self) -> None:
        self._index: dict[tuple[str, str], int] = {}
        self._items: list[Citation] = []

    def mark(self, citations: list[Citation]) -> str:
        """인용 목록을 `[^1][^2][^3] 외 N건` 표기로 바꾼다(각주는 최대 3개만, JSON에는 전체)."""
        marks = []
        for c in citations[:MAX_MARKS]:
            key = (c.source_type, c.ref)
            if key not in self._index:
                self._items.append(c)
                self._index[key] = len(self._items)
            marks.append(f"[^{self._index[key]}]")
        hidden = len(citations) - MAX_MARKS
        return "".join(marks) + (f" 외 {hidden}건" if hidden > 0 else "")

    def lines(self) -> list[str]:
        source = {"news": "뉴스", "disclosure": "공시", "business_report": "사업보고서"}
        out = []
        for i, c in enumerate(self._items, start=1):
            url = citation_url(c)
            date = f" ({c.date})" if c.date else ""
            link = f" — {url}" if url else ""
            out.append(f"[^{i}]: [{source[c.source_type]}] {c.title}{date}{link}")
        return out


def _cell(text: str) -> str:
    return " ".join(text.replace("|", "/").split())


def _risk_lines(items: list[RiskItem], notes: _Footnotes) -> list[str]:
    lines: list[str] = []
    for item in items:
        lines.append(f"- **{item.title}** {notes.mark(item.citations)}")
        lines.append(f"  {item.description}")
        if item.relevance_to_job:
            lines.append(f"  - 직무 연결: {item.relevance_to_job}")
    return lines


def _section_company(brief: JobBrief) -> list[str]:
    out = ["## 1. 회사 한눈에 보기", ""]
    c = brief.company
    if not brief.data_availability.get("dart", False):
        out.append(
            f"{NO_DATA}: DART에서 회사를 찾지 못했습니다(비상장 등) 또는 선택하지 않았습니다."
        )
    elif not c.available:
        reason = brief.errors.get("company_snapshot") or "재무 데이터가 적재되어 있지 않습니다."
        out.append(f"{NO_DATA}: {reason}")
    else:
        out.append(c.summary)
        out += ["", format_financials_table(c.financials)]
        basis = {"CFS": "연결", "OFS": "별도"}.get(c.fs_basis or "", "")
        out.append(f"\n(기준: {basis}재무제표, 금액은 사업보고서 기준)")
        if c.talking_points:
            out += ["", "**활용 포인트**", *[f"- {p}" for p in c.talking_points]]
    return out + [""]


def _section_news(brief: JobBrief, notes: _Footnotes) -> list[str]:
    out = ["## 2. 요즘 이 회사는", ""]
    news = brief.news
    if "news_digest" in brief.errors:
        out.append(f"{NO_DATA}: 뉴스·공시 요약을 만들지 못했습니다({brief.errors['news_digest']}).")
        return out + [""]
    if not news.topics:
        out.append(f"{NO_DATA}: 요약할 최근 기사·공시가 없습니다.")
        return out + [""]
    if news.covered_days is not None:
        out.append(
            f"*최근 {news.covered_days}일 뉴스 기준 ({news.news_from} ~ {news.news_to}, "
            f"요청 {news.requested_days}일)*"
        )
        out.append("")
    for topic in news.topics:
        out.append(f"- **{topic.headline}** {notes.mark(topic.citations)}")
        out.append(f"  {topic.summary}")
    return out + [""]


def _section_risks(brief: JobBrief, notes: _Footnotes) -> list[str]:
    out = ["## 3. 리스크와 사업 방향", ""]
    if not brief.data_availability.get("report", False):
        why = brief.errors.get("risk_analysis") or (
            "색인된 사업보고서가 없습니다(비상장이거나 적재하지 않음)."
        )
        return out + [f"{NO_DATA}: {why}", ""]
    year = f"{brief.report_year} 사업보고서 기준" if brief.report_year else "사업보고서 기준"
    out += [f"*{year}*", "", "### 리스크", ""]
    out += _risk_lines(brief.risks, notes) or [NO_DATA]
    out += ["", "### 사업 방향", ""]
    out += _risk_lines(brief.business_direction, notes) or [NO_DATA]
    return out + [""]


def _section_gap(brief: JobBrief) -> list[str]:
    p = brief.posting
    out = ["## 4. 공고 분석과 내 갭", ""]
    out.append(f"- 회사/직무: {p.company_name} / {p.job_title}")
    if p.deadline:
        out.append(f"- 마감: {p.deadline}")
    if p.responsibilities:
        out.append("- 주요 업무: " + "; ".join(p.responsibilities))
    if p.keywords:
        out.append("- 핵심 키워드: " + ", ".join(p.keywords))
    for q in p.essay_questions:
        limit = f" ({q.char_limit}자)" if q.char_limit else ""
        out.append(f"- 자소서 문항 {q.id}{limit}: {q.text}")
    out.append("")
    if not brief.gaps:
        reason = brief.errors.get("gap_analysis") or "갭 분석 결과가 없습니다."
        return out + [f"{NO_DATA}: {reason}", ""]
    if not brief.data_availability.get("experiences", False):
        out += ["> 경험 DB가 비어 있어 모든 역량이 '없음'으로 표시됩니다.", ""]
    required = {r.name: r.required for r in p.requirements}
    out += ["| 요구 역량 | 구분 | 판정 | 근거 경험 |", "|---|---|---|---|"]
    for g in brief.gaps:
        kind = "필수" if required.get(g.requirement, True) else "우대"
        ids = ", ".join(g.evidence_experience_ids) or "-"
        out.append(f"| {_cell(g.requirement)} | {kind} | {STRENGTH_LABEL[g.strength]} | {ids} |")
    out.append("")
    for g in brief.gaps:
        out.append(f"- **{g.requirement}** ({STRENGTH_LABEL[g.strength]}): {g.reasoning}")
        if g.suggestion:
            out.append(f"  - 보완: {g.suggestion}")
    if brief.fit_summary:
        out += ["", "**적합도 요약**", "", brief.fit_summary]
    return out + [""]


def render_markdown(brief: JobBrief) -> str:
    """브리프를 마크다운으로. 데이터 없는 섹션은 이유를 한 줄로 적는다."""
    notes = _Footnotes()
    p = brief.posting
    header = [
        f"# {p.company_name} — {p.job_title} 지원 브리프",
        "",
        f"생성: {brief.created_at:%Y-%m-%d %H:%M}",
        "",
    ]
    body = [
        *_section_company(brief),
        *_section_news(brief, notes),
        *_section_risks(brief, notes),
        *_section_gap(brief),
    ]
    footer: list[str] = []
    if brief.errors:
        footer += ["## 생성 중 문제", ""]
        footer += [f"- {node}: {msg}" for node, msg in brief.errors.items()]
        footer.append("")
    if notes.lines():
        footer += ["## 출처", "", *notes.lines(), ""]
    return "\n".join([*header, *body, *footer])
