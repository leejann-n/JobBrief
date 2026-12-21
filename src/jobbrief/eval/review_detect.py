"""E7 흠 탐지·오탐 집계(LLM 호출 없음). 블라인드 judge가 붙인 지적 분류와 정답표를 비교한다.

- 탐지(주 지표): 흠이 있는 (초안, 유형) 7쌍 중 첨삭이 그 유형을 지적한 쌍의 비율. 목표 ≥ 0.85.
- 유형 오탐(사전 등록 판정 기준): 흠이 없는 (초안, 유형) 33쌍 중 지적된 비율. 목표 ≤ 0.20.
- 기타 지적: 정의된 흠 유형 밖의 지적(`other`, 예외 없는 파생 분류). 목표 없음.
  사람이 타당/부당을 판정한다.
- 글자 수(`length`) 지적은 코드가 판단하므로 여기서 세지 않는다.
- 보조: 해당 루브릭 축 점수가 3 이하인 비율(탐지)과 3 이하인 오탐 비율.
- 정답표 `scoring_rules`(v2)의 파생·동일 흠 규칙은 아래 `RULE_CATEGORIES`로 구현한다.
  정답표는 수정하지 않으며, 테스트가 이 상수와 정답표의 흠·처리 방식이 같은지 확인한다.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

LLM_FLAWS = ("not_front_loaded", "no_numbers", "no_company_link", "off_intent")
DERIVED = ("no_motivation", "no_aspiration", "aspiration_vague")
TAG_CATEGORIES = (*LLM_FLAWS, *DERIVED, "length", "other", "none")
AXIS_FOR_FLAW = {
    "not_front_loaded": "structure",
    "no_numbers": "specificity",
    "no_company_link": "company_fit",
    "off_intent": "intent_fit",
}
LOW_SCORE = 3  # 이 점수 이하면 해당 흠을 점수로 잡았다고 본다
TARGET_DETECTION = 0.85
TARGET_FALSE_ALARM = 0.20

# 정답표 scoring_rules.per_draft의 구현: 초안 → (처리, 흠, 이 흠으로 계산하거나 파생으로 보는 분류)
RULE_CATEGORIES: dict[str, tuple[str, str, frozenset[str]]] = {
    "f4": (
        "derived",
        "off_intent",
        frozenset({"no_motivation", "no_aspiration", "no_company_link"}),
    ),
    "f3": ("same_flaw", "no_company_link", frozenset({"aspiration_vague"})),
    "m2": ("same_flaw", "no_company_link", frozenset({"aspiration_vague"})),
}
# v2 집계용: f4의 "지원 동기가 앞에 없음(구조)" 지적도 파생이다(정답표 scoring_rules.f4 첫 항목).
# v1에서는 judge가 이를 not_front_loaded로 분류하면 규칙이 적용되지 않았다(fp-33, 정정은 review_fp).
RULE_CATEGORIES_V2: dict[str, tuple[str, str, frozenset[str]]] = {
    **RULE_CATEGORIES,
    "f4": (
        "derived",
        "off_intent",
        frozenset({"no_motivation", "no_aspiration", "no_company_link", "not_front_loaded"}),
    ),
}


class DraftDetection(BaseModel):
    """초안 1건의 판정: 탐지한 흠, 오탐, 파생 지적, 기타 지적."""

    draft_id: str
    planted: list[str] = Field(default_factory=list)  # 정답표의 LLM 탐지 대상 흠
    detected: list[str] = Field(default_factory=list)  # 심은 흠 중 잡은 것
    false_alarms: list[str] = Field(default_factory=list)  # 심지 않은 유형 중 지적한 것
    derived_findings: list[str] = Field(default_factory=list)  # 파생으로 보고 오탐에서 뺀 지적 id
    other_findings: list[str] = Field(default_factory=list)  # 기타 지적 id
    score_detected: list[str] = Field(default_factory=list)  # 해당 축 점수 ≤ 3인 심은 흠
    score_false_alarms: list[str] = Field(default_factory=list)  # 해당 축 점수 ≤ 3인 안 심은 유형


def judge_draft(
    draft_id: str,
    flaws: list[str],
    tags: dict[str, list[str]],
    scores: dict[str, int],
    rules: dict[str, tuple[str, str, frozenset[str]]] | None = None,
) -> DraftDetection:
    """지적 id → 분류, 축 → 점수로 한 초안의 탐지·오탐·기타를 계산한다(`rules` 기본은 v1 규칙)."""
    table = RULE_CATEGORIES if rules is None else rules
    treatment, rule_flaw, rule_cats = table.get(draft_id, ("", "", frozenset()))
    planted = [f for f in LLM_FLAWS if f in flaws]
    present: set[str] = set()
    derived_ids: list[str] = []
    other_ids: list[str] = []
    for fid, cats in tags.items():
        cat_set = set(cats)
        if treatment == "derived" and cat_set & rule_cats:
            derived_ids.append(fid)  # 파생 지적은 오탐도 탐지도 아니다
        for flaw in LLM_FLAWS:
            if flaw in cat_set and not (treatment == "derived" and flaw in rule_cats):
                present.add(flaw)
        if treatment == "same_flaw" and cat_set & rule_cats:
            present.add(rule_flaw)  # 예: 포부가 막연함 → 회사 연결 없음과 같은 흠
        stray = cat_set & (set(DERIVED) - rule_cats)  # 예외 규칙이 없는 파생 분류는 기타 지적
        if "other" in cat_set or stray:
            other_ids.append(fid)
    return DraftDetection(
        draft_id=draft_id,
        planted=planted,
        detected=[f for f in planted if f in present],
        false_alarms=[f for f in LLM_FLAWS if f not in planted and f in present],
        derived_findings=sorted(set(derived_ids)),
        other_findings=other_ids,
        score_detected=[f for f in planted if scores.get(AXIS_FOR_FLAW[f], 5) <= LOW_SCORE],
        score_false_alarms=[
            f
            for f in LLM_FLAWS
            if f not in planted and scores.get(AXIS_FOR_FLAW[f], 5) <= LOW_SCORE
        ],
    )


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def aggregate(results: list[DraftDetection]) -> dict[str, Any]:
    """탐지율·오탐률(주·보조)과 유형별 표를 만든다."""
    planted_n = sum(len(r.planted) for r in results)
    clean_n = sum(len(LLM_FLAWS) - len(r.planted) for r in results)
    detected_n = sum(len(r.detected) for r in results)
    false_n = sum(len(r.false_alarms) for r in results)
    detection = _rate(detected_n, planted_n)
    false_rate = _rate(false_n, clean_n)
    by_flaw: dict[str, dict[str, float]] = {}
    for flaw in LLM_FLAWS:
        pl = [r for r in results if flaw in r.planted]
        cl = [r for r in results if flaw not in r.planted]
        by_flaw[flaw] = {
            "심은 초안": float(len(pl)),
            "탐지": float(sum(flaw in r.detected for r in pl)),
            "흠 없는 초안": float(len(cl)),
            "오탐": float(sum(flaw in r.false_alarms for r in cl)),
        }
    return {
        "planted_pairs": planted_n,
        "detected_pairs": detected_n,
        "detection_rate": detection,
        "detection_target": TARGET_DETECTION,
        "detection_passed": None if detection is None else detection >= TARGET_DETECTION,
        "clean_pairs": clean_n,
        "false_alarm_pairs": false_n,
        "false_alarm_rate": false_rate,
        "false_alarm_target": TARGET_FALSE_ALARM,
        "false_alarm_passed": None if false_rate is None else false_rate <= TARGET_FALSE_ALARM,
        "score_detection_rate": _rate(sum(len(r.score_detected) for r in results), planted_n),
        "score_false_alarm_rate": _rate(sum(len(r.score_false_alarms) for r in results), clean_n),
        "derived_findings": sum(len(r.derived_findings) for r in results),
        "other_findings": sum(len(r.other_findings) for r in results),
        "_by_flaw": by_flaw,
    }
