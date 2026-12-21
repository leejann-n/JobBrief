"""데모용 재무 질의 예시를 만든다(유료: 질문 수만큼 LLM 호출). 결과는 `data/demo/finance_qa.json`.

질문마다 실제 DB로 `ask_finance`를 한 번 돌려 답을 저장한다. 호출 비용이 `--max-cost`에 닿으면
다음 질문 전에 멈추고 아무것도 저장하지 않는다. 모호한 질문 유형(평가 t13)은 넣지 않는다.
같은 이름의 파일이 있으면 `--force` 없이는 덮어쓰지 않는다.

예) uv run python scripts/make_demo_finance_qa.py --max-cost 0.2
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import date
from pathlib import Path

from jobbrief.analysis.finance_qa import ask_finance
from jobbrief.config import get_settings
from jobbrief.db.connection import connect_readonly
from jobbrief.db.sandbox import build_sandbox
from jobbrief.eval.performance import cost_usd
from jobbrief.llm.client import AnthropicClient
from jobbrief.schemas.finance_qa import FinanceQaDemo, FinanceQaExample

logger = logging.getLogger(__name__)
AS_OF = date(2026, 12, 21)
# (종류, 질문). 평가의 개발용·시험용 질문과 겹치지 않는 문장으로 쓴다.
QUESTIONS: tuple[tuple[str, str], ...] = (
    ("single", "삼성전자 작년 영업이익이 얼마였어?"),
    ("year_compare", "삼성전자 순이익이 2023년부터 2025년까지 어떻게 변했는지 연도별로 보여줘"),
    ("year_compare", "삼성전자 매출은 2024년보다 2025년에 몇 % 늘었어?"),
    ("corp_compare", "삼성전자랑 NAVER 중에 2025년 영업이익률이 더 높은 곳은?"),
    ("ratio", "삼성전자 2024년 부채비율 알려줘"),
    ("refusal", "삼성전자 2021년 영업이익은 얼마였어?"),
)
OUT = "finance_qa.json"


def main() -> int:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max-cost", type=float, default=0.2, help="LLM 비용 상한(USD)")
    parser.add_argument("--force", action="store_true", help="기존 파일을 덮어쓴다")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    out = Path(get_settings().demo_data_dir) / OUT
    if out.exists() and not args.force:
        raise SystemExit(f"{out.name}이(가) 이미 있습니다(--force로 덮어쓰기)")
    llm = AnthropicClient()
    source = connect_readonly()
    try:
        box = build_sandbox(source)
    finally:
        source.close()
    examples: list[FinanceQaExample] = []
    for index, (kind, question) in enumerate(QUESTIONS, start=1):
        spent = cost_usd(llm.usage.snapshot())
        if spent >= args.max_cost:
            raise SystemExit(
                f"비용 상한 도달(${spent:.4f} >= ${args.max_cost}): 저장하지 않고 멈춤"
            )
        answer = ask_finance(question, llm=llm, box=box, as_of=AS_OF)
        examples.append(FinanceQaExample(id=f"q{index}", kind=kind, answer=answer))
        print(f"[{answer.status}] {question} -> {answer.sentence or answer.message}")
    demo = FinanceQaDemo(as_of=AS_OF.isoformat(), model=get_settings().llm_model, examples=examples)
    out.write_text(
        json.dumps(demo.model_dump(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"저장: {out} · LLM 비용 ${cost_usd(llm.usage.snapshot()):.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
