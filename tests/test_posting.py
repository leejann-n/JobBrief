"""공고 파싱 테스트(FakeLLM)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from jobbrief.analysis.posting import (
    load_posting,
    normalize_skill_name,
    parse_posting,
    save_posting,
)
from jobbrief.llm.fake import FakeLLMClient

FIXTURES = Path(__file__).parent / "fixtures" / "postings"
POSTING_A = (FIXTURES / "posting_a.txt").read_text(encoding="utf-8")


def _req(name: str, evidence: str, required: bool = True, category: str = "hard_skill") -> dict:
    return {"name": name, "category": category, "required": required, "evidence_text": evidence}


def _response(requirements: list[dict]) -> str:
    return json.dumps(
        {
            "company_name": "삼성전자",
            "job_title": "반도체 공정 데이터 분석",
            "responsibilities": ["공정 데이터 전처리"],
            "requirements": requirements,
            "essay_questions": [{"id": "q1", "text": "지원 동기", "char_limit": 700}],
            "deadline": "2026-12-31",
            "keywords": ["반도체"],
        },
        ensure_ascii=False,
    )


def test_normalize_skill_name_aliases_and_spaces() -> None:
    assert normalize_skill_name("  파이썬 ") == "Python"
    assert normalize_skill_name("python") == "Python"
    assert normalize_skill_name("S Q L") == "SQL"
    assert normalize_skill_name("머신러닝  모델링") == "머신러닝 모델링"


def test_parse_posting_normalizes_and_dedups() -> None:
    llm = FakeLLMClient(
        [
            _response(
                [
                    _req("Python", "Python 활용 데이터 분석 경험"),
                    _req("파이썬", "파이썬 기반 시각화", required=False),  # 중복(우대) → 필수 유지
                    _req("sql", "SQL을 이용한 데이터 추출 능력"),
                ]
            )
        ]
    )
    posting = parse_posting(POSTING_A, llm=llm)
    assert [r.name for r in posting.requirements] == ["Python", "SQL"]
    assert posting.requirements[0].required is True
    assert posting.essay_questions[0].char_limit == 700
    assert len(llm.calls) == 1


def test_duplicate_preferred_then_required_becomes_required() -> None:
    llm = FakeLLMClient(
        [
            _response(
                [
                    _req("Python", "파이썬 기반 시각화", required=False),
                    _req("파이썬", "Python 활용 데이터 분석 경험", required=True),
                ]
            )
        ]
    )
    posting = parse_posting(POSTING_A, llm=llm)
    assert len(posting.requirements) == 1 and posting.requirements[0].required is True


def test_hallucinated_evidence_logs_warning(caplog: pytest.LogCaptureFixture) -> None:
    llm = FakeLLMClient([_response([_req("Rust", "Rust로 시스템 프로그래밍 경험")])])
    with caplog.at_level(logging.WARNING):
        parse_posting(POSTING_A, llm=llm)
    assert any("환각" in r.message and "Rust" in r.message for r in caplog.records)


def test_whitespace_difference_in_evidence_is_not_flagged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    llm = FakeLLMClient([_response([_req("SQL", "SQL을  이용한\n데이터 추출 능력")])])
    with caplog.at_level(logging.WARNING):
        parse_posting(POSTING_A, llm=llm)
    assert not any("환각" in r.message for r in caplog.records)


def test_save_and_load_roundtrip(tmp_path: Path) -> None:
    llm = FakeLLMClient([_response([_req("Python", "Python 활용 데이터 분석 경험")])])
    posting = parse_posting(POSTING_A, llm=llm)
    path = save_posting(posting, tmp_path / "sub" / "a.posting.json")
    assert load_posting(path) == posting


def test_empty_text_rejected() -> None:
    with pytest.raises(ValueError):
        parse_posting("  \n", llm=FakeLLMClient([]))


def test_truncated_json_triggers_retry() -> None:
    llm = FakeLLMClient(
        ['{"company_name": "삼성전자", "job_title": "x", "requirements": [', _response([])]
    )
    posting = parse_posting(POSTING_A, llm=llm)
    assert posting.company_name == "삼성전자" and len(llm.calls) == 2
