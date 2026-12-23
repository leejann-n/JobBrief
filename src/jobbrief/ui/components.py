"""공통 UI 컴포넌트: 출처 링크, 데이터 없음 상자, 진행 표시."""

from __future__ import annotations

import streamlit as st

from jobbrief.graph.footnotes import SOURCE_LABEL, citation_url
from jobbrief.graph.state import NODE_LABELS
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.report import SNIPPET_MAX
from jobbrief.ui.notice import notice, notice_html
from jobbrief.ui.runner import BriefRun, BriefView
from jobbrief.ui.state import brief_title, current_brief

STATUS_WORD = {"start": "진행 중", "done": "완료", "error": "실패"}
SKIPPED = "재무·리스크 분석을 건너뜁니다."
FLOW_NODES = (
    "parse_posting",
    "resolve_company",
    "prepare_company_data",
    "company_snapshot",
    "news_digest",
    "risk_analysis",
    "load_experiences",
    "gap_analysis",
    "key_summary",
    "assemble_brief",
)


def require_brief() -> JobBrief | None:
    """서류·면접 탭 상단: '현재 브리프: 회사 / 직무'. 브리프가 없으면 분석 탭으로 안내하고 None."""
    brief = current_brief()
    if brief is None:
        notice(
            "info",
            "현재 브리프가 없습니다. **분석 탭**에서 브리프를 만들거나 사이드바에서 불러오세요.",
        )
        return None
    st.markdown(f"**현재 브리프: {brief_title(brief)}**")
    return brief


def no_data(reason: str) -> None:
    """ "데이터 없음" 섹션의 이유 안내 상자."""
    notice("info", f"**데이터 없음** — {reason}")


def company_missing_reason(view: BriefView) -> str | None:
    """회사를 특정하지 못했을 때의 실제 원인 하나. 특정됐으면 None."""
    if view.corp_code is not None:
        return None
    if view.company_resolution == "user_none":
        return f"회사 선택 화면에서 '해당 없음'을 선택했습니다. {SKIPPED}"
    if view.company_resolution == "not_found":
        return f"DART에서 회사를 찾지 못했습니다(미등록이거나 이름이 다름). {SKIPPED}"
    return "회사를 특정하지 못했습니다."


def company_skip_reason(view: BriefView) -> str | None:
    """재무·리스크가 없는 이유. 회사 매칭 실패와 공시 없음을 구분한다.

    자료가 있거나 가져오다 실패한 경우는 None(호출부가 실패 내용을 그대로 보인다).
    """
    if reason := company_missing_reason(view):
        return reason
    company = view.company
    if company is None or company.available or view.risk_available:
        return None
    if {"prepare_company_data.financials", "company_snapshot"} & view.errors.keys():
        return None
    # 공시가 있거나 조회에 실패했으면 "공시가 없는 회사"라고 말할 수 없다
    if (view.news and view.news.disclosures) or "news_digest" in view.errors:
        return f"DART에 사업보고서 재무제표가 없는 회사라 {SKIPPED}"
    return f"DART 공시가 없는 회사라 {SKIPPED}"


def has_financial_data(brief: JobBrief) -> bool:
    """이 브리프의 회사에 재무 자료가 있는지. 표시가 없는 옛 브리프는 있다고 본다."""
    dart = brief.data_availability.get("dart")
    return dart is not False and not (dart and not brief.company.available)


def citation_markdown(c: Citation) -> str:
    """출처 한 건을 `[유형] 제목 (날짜)` 링크 한 줄로."""
    url = citation_url(c)
    date = f" ({c.date})" if c.date else ""
    label = f"[{SOURCE_LABEL[c.source_type]}] {c.title}{date}"
    return f"[{label}]({url})" if url else label


def md_safe(text: str) -> str:
    """마크다운으로 그릴 글의 "~"를 글자 그대로. 두 개가 만나면 사이가 취소선이 된다.

    `unsafe_allow_html` HTML 블록 안에는 쓰지 않는다(그 안에서는 "\\"가 그대로 보인다).
    """
    return text.replace("~", "\\~")


def _is_table_line(line: str) -> bool:
    """표 조각(칸 구분선이 있거나 숫자·기호뿐인 줄)."""
    return "|" in line or not any(ch.isalpha() for ch in line)


def excerpt(snippet: str) -> str:
    """화면에 보일 인용 원문. 표 조각 줄은 빼고, 200자에서 잘린 끝 낱말은 버린다.

    저장된 `snippet`은 그대로 두고 표시만 다듬는다. 남는 문장이 없으면 빈 문자열.
    """
    lines = [line.strip() for line in snippet.splitlines() if line.strip()]
    kept = [line for line in lines if not _is_table_line(line)]
    text = " ".join(" ".join(kept).split())
    # 마지막 줄이 남아 있을 때만 문장 중간이 잘린 것이다
    if text and len(snippet) >= SNIPPET_MAX and kept[-1] == lines[-1]:
        text = (text.rsplit(" ", 1)[0] if " " in text else text) + "…"
    return text


def citation_list(citations: list[Citation]) -> None:
    """출처 링크 목록(클릭하면 DART 뷰어·기사 원문으로 이동)."""
    for c in citations:
        st.markdown(f"- {citation_markdown(c)}")


def render_progress(run: BriefRun, container: st.delta_generator.DeltaGenerator) -> None:
    """노드별 진행 표시와 '회사 데이터 준비 중' 안내."""
    with container:
        if run.running:
            label = "브리프를 만드는 중…"
            state = "running"
        elif run.failure:
            label, state = "브리프 생성 실패", "error"
        elif run.step and run.step.request:
            label, state = "회사를 선택해 주세요", "running"
        else:
            label, state = "브리프 완성", "complete"
        # `with`를 쓰지 않는다: 블록을 빠져나올 때 Streamlit이 "running"을 "complete"로 바꾼다
        box = st.status(label, state=state, expanded=run.running)
        for node in FLOW_NODES:
            status = run.statuses.get(node)
            if status is None:
                continue
            sec = f" ({run.seconds[node]}초)" if node in run.seconds else ""
            line = f"{STATUS_WORD[status]} · {NODE_LABELS.get(node, node)}{sec}"
            if status == "error":
                box.markdown(f'<span class="jb-fail">{line}</span>', unsafe_allow_html=True)
            else:
                box.markdown(line)
        if run.preparing:
            box.markdown(
                notice_html(
                    "info",
                    "**회사 데이터 준비 중** (약 3~4분). 처음 보는 회사의 재무·사업보고서를 "
                    "내려받아 색인하는 중입니다. 첫 1회만 오래 걸리고, 다음부터는 바로 됩니다.",
                ),
                unsafe_allow_html=True,
            )
        elif run.prepare_was_fast:
            box.caption("이미 준비된 회사라 데이터 준비 없이 바로 분석합니다.")
