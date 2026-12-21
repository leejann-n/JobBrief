"""공고와 경험 DB로 갭 분석을 하고, 회사 정보(스냅샷·리스크)를 맥락으로 쓴다."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from jobbrief.analysis.company import build_company_snapshot, find_corp_code
from jobbrief.analysis.experience import ExperienceStore
from jobbrief.analysis.gap import analyze_gap, build_company_context
from jobbrief.analysis.posting import load_posting, parse_posting
from jobbrief.analysis.risk import analyze_risks
from jobbrief.config import get_settings
from jobbrief.llm.client import AnthropicClient
from jobbrief.logging_setup import setup_logging
from jobbrief.schemas.brief import RiskAnalysis
from jobbrief.schemas.company import CompanySnapshot

logger = logging.getLogger("analyze_gap")
MARK = {"strong": "강함", "partial": "부분", "none": "없음"}


def _print_items(title: str, items: list) -> None:
    print(f"\n[{title}]")
    for item in items:
        print(f"  - {item.title}")
        print(f"    {item.description}")
        if item.relevance_to_job:
            print(f"    직무 연결: {item.relevance_to_job}")
        for c in item.citations:
            print(f"    출처: {c.ref} ({c.title})")


def main() -> None:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--posting", type=Path, help="공고 텍스트 파일(LLM으로 파싱)")
    source.add_argument(
        "--posting-json", type=Path, help="parse_posting.py가 저장한 JSON(재파싱 없음)"
    )
    parser.add_argument("--store", type=Path, help="경험 DB 경로(기본 data/user/experiences.json)")
    parser.add_argument("--corp-code", help="DART 고유번호(없으면 공고의 회사명으로 검색)")
    parser.add_argument("--no-company", action="store_true", help="스냅샷·리스크 없이 갭만 분석")
    args = parser.parse_args()

    setup_logging()
    settings = get_settings()
    llm = AnthropicClient()
    if args.posting_json:
        posting = load_posting(args.posting_json)
    else:
        posting = parse_posting(args.posting.read_text(encoding="utf-8-sig"), llm=llm)
    n_req = len(posting.requirements)
    print(f"공고: {posting.company_name} / {posting.job_title}  (요구 역량 {n_req}개)")

    snapshot: CompanySnapshot | None = None
    risks: RiskAnalysis | None = None
    if not args.no_company:
        corp_code = args.corp_code or find_corp_code(posting.company_name)
        if corp_code is None:
            logger.warning(
                "'%s'의 고유번호를 특정하지 못해 회사 정보 없이 진행합니다", posting.company_name
            )
        else:
            snapshot = build_company_snapshot(corp_code, llm=llm)
            risks = analyze_risks(corp_code, posting.company_name, posting, llm=llm)
            print(f"\n[기업 요약] {snapshot.summary if snapshot.available else '데이터 없음'}")
            if risks.available:
                _print_items(f"리스크 ({risks.report_year} 사업보고서)", risks.risks)
                _print_items("사업 방향", risks.business_direction)
            else:
                print("\n[리스크] 색인된 사업보고서 없음(scripts/build_index.py 먼저 실행)")

    experiences = ExperienceStore(args.store or settings.user_dir / "experiences.json").load()
    result = analyze_gap(
        posting, experiences, build_company_context(posting, snapshot, risks), llm=llm
    )
    print("\n[갭 분석]")
    required = {r.name: r.required for r in posting.requirements}
    for g in result.gaps:
        tag = "필수" if required.get(g.requirement) else "우대"
        print(f"  [{tag}] {g.requirement}: {MARK[g.strength]}  근거={g.evidence_experience_ids}")
        print(f"        {g.reasoning}")
        if g.suggestion:
            print(f"        보완: {g.suggestion}")
    print(f"\n적합도 요약: {result.fit_summary}")
    print(f"LLM 토큰: in={llm.usage.input_tokens} out={llm.usage.output_tokens}")


if __name__ == "__main__":
    main()
