"""브리프 그래프의 노드 구현. 연결(엣지)은 `brief_graph.py`가 맡는다.

- 공고 파싱과 브리프 조립만 핵심 노드라 실패하면 그래프가 멈춘다.
- 나머지 노드는 실패해도 섹션만 비우고(`fallback`) `errors`에 기록한다.
- 노드가 시작·완료·실패할 때마다 `deps.on_event`로 `BriefEvent`를 알려,
  UI가 섹션이 끝나는 대로 순차 표시할 수 있다.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from langgraph.errors import GraphInterrupt
from langgraph.types import interrupt

from jobbrief.analysis.company import build_company_snapshot
from jobbrief.analysis.disclosures import build_disclosure_digest
from jobbrief.analysis.gap import analyze_gap, build_company_context
from jobbrief.analysis.key_summary import build_evidence, build_key_points
from jobbrief.analysis.posting import parse_posting as parse_posting_text
from jobbrief.analysis.risk import analyze_risks
from jobbrief.analysis.verify import verify_items
from jobbrief.config import get_settings
from jobbrief.data.dart.corp_codes import (
    normalize_company_name,
    pick_unique_candidate,
    search_company,
)
from jobbrief.db.metrics import get_key_metrics
from jobbrief.graph.deps import BriefDeps
from jobbrief.graph.state import BriefEvent, BriefState
from jobbrief.schemas.brief import JobBrief, RiskAnalysis, RiskVerification
from jobbrief.schemas.company import CompanyCandidate, CompanySnapshot
from jobbrief.schemas.news import NewsDigest

logger = logging.getLogger(__name__)

MAX_CANDIDATES = 10
NO_COMPANY = "__none__"  # interrupt 재개 값: "해당 없음(DART 데이터 없이 진행)"

NodeFn = Callable[[BriefState], dict[str, Any]]


def make_brief_id(company_name: str, job_title: str, today: datetime) -> str:
    """`회사명-직무-YYYYMMDD` 슬러그(파일명에 안전한 문자만)."""
    base = f"{normalize_company_name(company_name)}-{job_title}"
    slug = re.sub(r"[^0-9A-Za-z가-힣]+", "-", base).strip("-")[:60].strip("-")
    return f"{slug or 'brief'}-{today:%Y%m%d}"


def _candidate_payload(company_name: str, candidates: list[CompanyCandidate]) -> dict[str, Any]:
    return {
        "company_name": company_name,
        "candidates": [
            {
                "corp_code": c.corp_code,
                "corp_name": c.corp_name,
                "stock_code": c.stock_code,
                "match_type": c.match_type,
            }
            for c in candidates[:MAX_CANDIDATES]
        ],
    }


def build_nodes(deps: BriefDeps) -> dict[str, NodeFn]:
    """의존성을 주입한 노드 함수들(이벤트·시간 기록·부분 실패 처리 포함). 키는 노드 이름."""

    def emit(event: BriefEvent) -> None:
        if deps.on_event is None:
            return
        try:
            deps.on_event(event)
        except Exception:  # UI 콜백 오류가 분석을 깨뜨리면 안 된다
            logger.exception("이벤트 콜백 오류(무시)")

    def node(
        name: str,
        fn: NodeFn,
        *,
        critical: bool = False,
        fallback: NodeFn = lambda state: {},
    ) -> NodeFn:
        def run(state: BriefState) -> dict[str, Any]:
            emit(BriefEvent(node=name, status="start"))
            started = time.perf_counter()
            error: str | None = None
            try:
                update = fn(state)
            except GraphInterrupt:
                raise
            except Exception as exc:
                seconds = time.perf_counter() - started
                error = f"{type(exc).__name__}: {exc}"
                if critical:
                    emit(BriefEvent(node=name, status="error", seconds=seconds, error=error))
                    raise
                logger.exception("노드 실패(계속 진행): %s", name)
                update = {**fallback(state), "errors": {name: error}}
            seconds = time.perf_counter() - started
            emit(
                BriefEvent(
                    node=name,
                    status="error" if error else "done",
                    seconds=round(seconds, 2),
                    error=error,
                    update=dict(update),
                )
            )
            return {**update, "timings": {name: round(seconds, 2)}}

        return run

    # ── 노드 구현 ──
    def parse_posting_node(state: BriefState) -> dict[str, Any]:
        if "posting_override" in state:
            return {"posting": state["posting_override"]}
        return {"posting": parse_posting_text(state["posting_text"], llm=deps.llm)}

    def resolve_company_node(state: BriefState) -> dict[str, Any]:
        if state.get("corp_code_override"):
            return {"corp_code": state["corp_code_override"]}
        posting = state["posting"]
        conn = deps.conn_factory()
        try:
            candidates = search_company(conn, posting.company_name)
        finally:
            conn.close()
        if not candidates:
            logger.info("DART에서 '%s'를 찾지 못했습니다", posting.company_name)
            return {"corp_code": None, "company_candidates": [], "company_resolution": "not_found"}
        chosen = pick_unique_candidate(candidates)
        if chosen is not None:
            logger.info("회사 자동 선택: %s (%s)", chosen.corp_name, chosen.match_type)
            return {"corp_code": chosen.corp_code, "company_candidates": candidates}
        # interrupt는 재개 시 이 노드를 처음부터 다시 실행시키므로 이 노드는 가볍게 유지한다.
        answer = interrupt(_candidate_payload(posting.company_name, candidates))
        valid = {c.corp_code for c in candidates[:MAX_CANDIDATES]}
        if answer in (None, "", NO_COMPANY):
            return {
                "corp_code": None,
                "company_candidates": candidates,
                "company_resolution": "user_none",
            }
        if answer not in valid:
            raise ValueError(f"후보에 없는 고유번호입니다: {answer}")
        return {"corp_code": str(answer), "company_candidates": candidates}

    def prepare_company_data_node(state: BriefState) -> dict[str, Any]:
        corp = state.get("corp_code")
        if not corp:
            return {}
        errors: dict[str, str] = {}
        if deps.ensure_financials is not None:
            conn = deps.conn_factory()
            try:
                has_financials = bool(get_key_metrics(corp, 1, conn))
            finally:
                conn.close()
            if not has_financials:
                try:
                    deps.ensure_financials(corp)
                except Exception as exc:
                    errors["prepare_company_data.financials"] = f"{type(exc).__name__}: {exc}"
        if deps.ensure_index is not None and not deps.has_index(corp):
            try:
                deps.ensure_index(corp)
            except Exception as exc:
                errors["prepare_company_data.index"] = f"{type(exc).__name__}: {exc}"
        return {"errors": errors} if errors else {}

    def company_snapshot_node(state: BriefState) -> dict[str, Any]:
        conn = deps.conn_factory()
        try:
            snap = build_company_snapshot(
                state.get("corp_code"), llm=deps.llm, conn=conn, retriever=deps.retriever
            )
        finally:
            conn.close()
        return {"company": snap}

    def lookback_days() -> int:
        return deps.news_days or get_settings().news_lookback_days

    def news_digest_node(state: BriefState) -> dict[str, Any]:
        # 노드·필드 이름은 저장 파일 호환을 위해 그대로 둔다. 하는 일은 공시 목록뿐이다(LLM 없음).
        digest = build_disclosure_digest(
            state.get("corp_code"), dart_client=deps.dart_client, days=lookback_days()
        )
        return {"news": digest}

    def risk_analysis_node(state: BriefState) -> dict[str, Any]:
        corp = state.get("corp_code")
        if not corp:
            return {"risks": [], "business_direction": [], "risk_available": False}
        posting = state["posting"]
        result = analyze_risks(
            corp, posting.company_name, posting, llm=deps.llm, retriever=deps.retriever
        )
        return {
            "risks": result.risks,
            "business_direction": result.business_direction,
            "risk_available": result.available,
            "report_year": result.report_year,
        }

    def verify_risks_node(state: BriefState) -> dict[str, Any]:
        """리스크 항목을 인용 청크와 대조해 근거 없는 구간을 지운다(꺼짐·항목 없음이면 통과)."""
        risks = state.get("risks", [])
        direction = state.get("business_direction", [])
        if not deps.verify_risks or not state.get("risk_available"):
            return {}
        lookup = deps.retriever
        if lookup is None:
            from jobbrief.rag.retriever import default_retriever

            lookup = default_retriever()
        result = verify_items(
            state["posting"].company_name,
            state.get("report_year"),
            risks,
            direction,
            llm=deps.llm,
            lookup=lookup,  # type: ignore[arg-type]  # ReportRetriever.chunks_by_id
        )
        return {
            "risks": result.risks,
            "business_direction": result.business_direction,
            "risk_verification": result.verification,
        }

    def load_experiences_node(state: BriefState) -> dict[str, Any]:
        return {"experiences": deps.experience_store.load()}

    def gap_analysis_node(state: BriefState) -> dict[str, Any]:
        risk_view = RiskAnalysis(
            risks=state.get("risks", []),
            business_direction=state.get("business_direction", []),
            available=state.get("risk_available", False),
            report_year=state.get("report_year"),
        )
        context = build_company_context(state["posting"], state.get("company"), risk_view)
        result = analyze_gap(state["posting"], state.get("experiences", []), context, llm=deps.llm)
        return {"gaps": result.gaps, "fit_summary": result.fit_summary}

    def key_summary_node(state: BriefState) -> dict[str, Any]:
        news = state.get("news")
        evidence = build_evidence(
            state["posting"],
            state.get("company"),
            news,
            state.get("risks", []),
            state.get("business_direction", []),
            state.get("gaps", []),
            state.get("fit_summary", ""),
        )
        return {"key_points": build_key_points(state["posting"], evidence, llm=deps.llm)}

    def assemble_brief_node(state: BriefState) -> dict[str, Any]:
        posting = state["posting"]
        now = deps.now()
        news = state.get("news") or NewsDigest(requested_days=lookback_days())
        brief = JobBrief(
            id=make_brief_id(posting.company_name, posting.job_title, now),
            created_at=now,
            posting=posting,
            company=state.get("company") or CompanySnapshot(corp_code=state.get("corp_code")),
            news=news,
            risks=state.get("risks", []),
            business_direction=state.get("business_direction", []),
            report_year=state.get("report_year"),
            risk_verification=state.get("risk_verification") or RiskVerification(),
            gaps=state.get("gaps", []),
            fit_summary=state.get("fit_summary", ""),
            key_points=state.get("key_points"),
            company_resolution=state.get("company_resolution", ""),
            data_availability={
                "dart": state.get("corp_code") is not None,
                "report": state.get("risk_available", False),
                "news": bool(news.disclosures),
                "experiences": bool(state.get("experiences")),
            },
            errors=dict(state.get("errors", {})),
            timings=dict(state.get("timings", {})),
        )
        deps.briefs_dir.mkdir(parents=True, exist_ok=True)
        (deps.briefs_dir / f"{brief.id}.json").write_text(
            brief.model_dump_json(indent=2), encoding="utf-8"
        )
        return {"brief": brief, "data_availability": brief.data_availability}

    # ── 실패 시 비워 둘 값 ──
    def unavailable_snapshot(state: BriefState) -> dict[str, Any]:
        return {"company": CompanySnapshot(corp_code=state.get("corp_code"), available=False)}

    def empty_news(state: BriefState) -> dict[str, Any]:
        return {"news": NewsDigest(requested_days=lookback_days())}

    def empty_risks(state: BriefState) -> dict[str, Any]:
        return {"risks": [], "business_direction": [], "risk_available": False}

    return {
        "parse_posting": node("parse_posting", parse_posting_node, critical=True),
        "resolve_company": node(
            "resolve_company", resolve_company_node, fallback=lambda s: {"corp_code": None}
        ),
        "prepare_company_data": node("prepare_company_data", prepare_company_data_node),
        "company_snapshot": node(
            "company_snapshot", company_snapshot_node, fallback=unavailable_snapshot
        ),
        "news_digest": node("news_digest", news_digest_node, fallback=empty_news),
        "risk_analysis": node("risk_analysis", risk_analysis_node, fallback=empty_risks),
        # 검증이 실패하면 검증 전 항목을 그대로 두고(state 유지) 오류만 기록한다.
        "verify_risks": node("verify_risks", verify_risks_node),
        "load_experiences": node(
            "load_experiences", load_experiences_node, fallback=lambda s: {"experiences": []}
        ),
        "gap_analysis": node(
            "gap_analysis",
            gap_analysis_node,
            fallback=lambda s: {"gaps": [], "fit_summary": ""},
        ),
        "key_summary": node(
            "key_summary", key_summary_node, fallback=lambda s: {"key_points": None}
        ),
        "assemble_brief": node("assemble_brief", assemble_brief_node, critical=True),
    }
