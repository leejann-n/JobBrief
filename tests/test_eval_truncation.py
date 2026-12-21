"""잘린 청크 집계 테스트. 토크나이저와 파서는 가짜로 바꾼다(모델 다운로드·DART 호출 없음)."""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from jobbrief.config import Settings
from jobbrief.eval import truncation
from jobbrief.eval.retrieval import Question
from jobbrief.schemas.report import Block, Section

SEC_LONG = "II. 사업의 내용 > 1. 사업의 개요"
SEC_SHORT = "II. 사업의 내용 > 2. 주요 제품"


class FakeTokenizer:
    """글자 수를 토큰 수로 본다."""

    def __call__(self, text: str, add_special_tokens: bool = True) -> dict:
        return {"input_ids": list(range(len(text)))}


def _question(qid: str, relevant: list[str]) -> Question:
    return Question(
        id=qid,
        corp_name="가짜회사",
        corp_code="00000001",
        rcept_no="20260101000001",
        question="질문",
        relevant_sections=relevant,
        reviewed=True,
    )


@pytest.fixture
def fake_env(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_mod = types.SimpleNamespace(
        AutoTokenizer=types.SimpleNamespace(from_pretrained=lambda _m: FakeTokenizer())
    )
    monkeypatch.setitem(sys.modules, "transformers", fake_mod)
    sections = [
        Section(
            path=SEC_LONG.split(" > "),
            title="1. 사업의 개요",
            blocks=[Block(kind="text", text="가" * 800)],
        ),
        Section(
            path=SEC_SHORT.split(" > "),
            title="2. 주요 제품",
            blocks=[Block(kind="text", text="나" * 50)],
        ),
    ]
    monkeypatch.setattr(truncation, "parse_report_file", lambda *a, **k: sections)


def test_counts_truncated_chunks_and_affected_questions(fake_env: None) -> None:
    questions = [_question("q1", [SEC_LONG]), _question("q2", [SEC_SHORT])]
    result = truncation.truncation_stats(
        questions, Settings(), model="fake/model", max_len=300, doc_prefix=""
    )
    m = result.metrics
    assert m["chunks_total"] == 2
    assert m["chunks_truncated"] == 1
    assert m["truncated_ratio"] == 0.5
    assert result.config["per_company"]["가짜회사"]["잘린 청크"] == 1
    # 잘린 청크가 있는 섹션이 정답인 질문만 영향권
    assert [f["id"] for f in result.failures] == ["q1"]
    assert m["questions_with_truncated_answer_chunk"] == 1
    assert Path(truncation.__file__).exists()
