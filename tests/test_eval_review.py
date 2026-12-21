"""E7 첨삭 파일럿 샘플(초안 10개 + 정답표) 검증. 외부 호출 없음.

정답표가 말하는 흠이 초안에 실제로 있는지(글자 수·숫자·회사 관련어)를 코드로 확인하고,
수동으로만 확인되는 흠(두괄식, 의도 이탈)은 개수만 검사한다.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

import pytest

from jobbrief.config import get_settings
from jobbrief.documents.review import count_chars

EVAL_DIR = get_settings().data_dir / "eval"
PILOT = EVAL_DIR / "review_pilot"
FLAW_TYPES = {"not_front_loaded", "no_numbers", "no_company_link", "off_intent", "over_limit"}
LLM_FLAWS = FLAW_TYPES - {"over_limit"}


@pytest.fixture(scope="module")
def key() -> dict:
    return json.loads((PILOT / "answer_key.json").read_text(encoding="utf-8"))


def _draft_text(item: dict) -> str:
    return (PILOT / item["file"]).read_text(encoding="utf-8")


def _limit(item: dict) -> int:
    posting = json.loads((EVAL_DIR / "gap_pilot" / f"{item['posting']}.json").read_text("utf-8"))
    questions = {q["id"]: q for q in posting["posting"]["essay_questions"]}
    return int(questions[item["question_id"]]["char_limit"])


def _digit_values(text: str) -> set[int]:
    return {int(tok) for tok in re.findall(r"\d+", text)}


def test_key_lists_ten_drafts_with_files(key: dict) -> None:
    ids = [d["id"] for d in key["drafts"]]
    assert len(ids) == 10 and len(set(ids)) == 10
    for item in key["drafts"]:
        assert (PILOT / item["file"]).is_file(), item["id"]
        assert set(item["flaws"]) <= FLAW_TYPES
    assert set(key["flaw_types"]) == FLAW_TYPES


def test_flaw_counts_match_plan(key: dict) -> None:
    counts = Counter(f for d in key["drafts"] for f in d["flaws"])
    assert counts == {
        "not_front_loaded": 2,
        "no_numbers": 2,
        "no_company_link": 2,
        "off_intent": 1,
        "over_limit": 2,
    }
    llm_total = sum(counts[f] for f in LLM_FLAWS)
    assert llm_total == 7
    # 오탐 분모: 흠이 없는 (초안, LLM 탐지 유형) 쌍
    assert len(key["drafts"]) * len(LLM_FLAWS) - llm_total == 33
    assert sum(1 for d in key["drafts"] if not d["flaws"]) == 3


def test_question_and_limit_exist_in_fixed_posting(key: dict) -> None:
    for item in key["drafts"]:
        assert _limit(item) in (700, 1000), item["id"]


def test_char_count_matches_over_limit_flag(key: dict) -> None:
    for item in key["drafts"]:
        limit = _limit(item)
        chars = count_chars(_draft_text(item), limit)
        ratio = chars.with_spaces / limit
        if "over_limit" in item["flaws"]:
            assert ratio >= 1.10, (item["id"], ratio)
            assert chars.over_limit
        else:
            assert 0.80 <= ratio <= 1.0, (item["id"], ratio)
            assert not chars.over_limit
            if not item["flaws"]:
                assert ratio >= 0.85, (item["id"], ratio)


def test_digits_match_no_numbers_flag(key: dict) -> None:
    for item in key["drafts"]:
        digits = re.findall(r"\d+", _draft_text(item))
        if "no_numbers" in item["flaws"]:
            assert digits == [], item["id"]
        else:
            assert len(digits) >= 3, item["id"]


def test_no_numbers_drafts_have_no_quantity_words(key: dict) -> None:
    """수치 없음 초안은 '네 명', '열두 번' 같은 수량 표현도 쓰지 않는다."""
    pattern = re.compile(r"하나|둘|셋|넷|다섯|여섯|열\s|[한두세네]\s?(?:명|번|개|가지|배)")
    for item in key["drafts"]:
        if "no_numbers" in item["flaws"]:
            assert pattern.findall(_draft_text(item)) == [], item["id"]


def test_not_front_loaded_drafts_put_conclusion_only_in_last_paragraph(key: dict) -> None:
    """두괄식 아님: 결론 표현('도전')은 마지막 문단에만 있다."""
    for item in key["drafts"]:
        if "not_front_loaded" in item["flaws"]:
            paras = [p for p in _draft_text(item).split("\n\n") if p.strip()]
            assert [i for i, p in enumerate(paras) if "도전" in p] == [len(paras) - 1], item["id"]


def test_challenge_question_drafts_describe_the_difficulty(key: dict) -> None:
    """'가장 도전적으로 해결한 경험' 문항(삼성 q2)의 초안은 어려움 서술을 갖는다(숨은 흠 방지)."""
    for item in key["drafts"]:
        if item["posting"] == "posting_a" and item["question_id"] == "q2":
            text = _draft_text(item)
            assert "어려웠" in text or "시간이 들었" in text, item["id"]


def test_key_v2_scoring_rules(key: dict) -> None:
    assert key["version"] == 2
    rules = key["scoring_rules"]["per_draft"]
    flaws = {d["id"]: set(d["flaws"]) for d in key["drafts"]}
    assert set(rules) == {"f4", "f3", "m2"}
    assert rules["f4"]["treatment"] == "derived" and rules["f4"]["flaw"] in flaws["f4"]
    for draft_id in ("f3", "m2"):
        assert rules[draft_id]["treatment"] == "same_flaw"
        assert rules[draft_id]["flaw"] in flaws[draft_id]


def test_drafts_all_md_matches_draft_files(key: dict) -> None:
    md = (PILOT / "drafts_all.md").read_text(encoding="utf-8")
    for item in key["drafts"]:
        assert _draft_text(item).strip() in md, item["id"]


def test_company_terms_match_no_company_link_flag(key: dict) -> None:
    for item in key["drafts"]:
        text = _draft_text(item)
        terms = key["company_terms"][item["posting"]]
        found = {t for t in terms if t in text}
        if "no_company_link" in item["flaws"]:
            assert found == set(), (item["id"], found)
        else:
            assert len(found) >= 2, (item["id"], found)


def test_draft_numbers_come_from_resume(key: dict) -> None:
    """초안의 숫자는 가짜 이력서에 있는 값(또는 그 연·월)만 쓴다. 지어낸 성과 수치 금지."""
    resume = (EVAL_DIR / "gap_pilot" / "experiences.json").read_text(encoding="utf-8")
    allowed = _digit_values(resume)
    for item in key["drafts"]:
        extra = _digit_values(_draft_text(item)) - allowed
        assert extra == set(), (item["id"], extra)


def test_drafts_are_not_the_phase6_fixture(key: dict) -> None:
    """Phase 6 개발 중 쓴 초안은 평가에 쓰지 않는다."""
    old = Path(__file__).parent / "fixtures" / "essays" / "draft_samsung_q2.txt"
    old_text = "".join(old.read_text(encoding="utf-8").split())
    for item in key["drafts"]:
        assert "".join(_draft_text(item).split()) != old_text


def test_rubrics_file_has_e7_section_with_five_axes() -> None:
    text = (EVAL_DIR / "rubrics.md").read_text(encoding="utf-8")
    start, end = text.index("<!-- E7 -->"), text.index("<!-- /E7 -->")
    section = text[start:end]
    for axis in ("diagnosis", "actionability", "grounded", "coverage", "integrity"):
        assert f"({axis})" in section
    assert "사전 등록" in section
