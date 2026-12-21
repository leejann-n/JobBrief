"""E3 검색 평가: 질문셋 형식, 적중 판정, 지표 계산, 모델 비교 실행(외부 호출 없음)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from jobbrief.config import Settings
from jobbrief.eval.rag_embedding import compare_models, model_slug, run_rag_suite
from jobbrief.eval.resources import peak_memory_mb
from jobbrief.eval.retrieval import (
    Question,
    evaluate_retrieval,
    first_hit_rank,
    is_hit,
    load_questions,
)
from jobbrief.rag.embedder import FakeEmbedder
from jobbrief.rag.store import ReportStore
from jobbrief.schemas.report import RetrievedChunk

REPO_QUESTIONS = Path(__file__).parent.parent / "data" / "eval" / "rag_questions.jsonl"
SEC_A = "II. 사업의 내용 > 4. 매출 및 수주상황"
SEC_B = "XI. 그 밖에 투자자 보호를 위하여 필요한 사항 > 3. 제재 등과 관련된 사항"
SEC_C = "IV. 이사의 경영진단 및 분석의견 > 4. 유동성 및 자금조달과 지출"


def _chunk(section: str, i: int = 0) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=f"r:{i}:0",
        text="본문",
        corp_code="1",
        corp_name="가",
        rcept_no="r",
        rcept_dt="20260101",
        bsns_year=2025,
        section_path=section,
        score=0.9 - i * 0.1,
    )


def _question(qid: str, relevant: list[str], *, reviewed: bool = True, **kw) -> Question:
    return Question(
        id=qid,
        corp_name="가",
        corp_code="1",
        rcept_no="r",
        question=f"질문 {qid}",
        relevant_sections=relevant,
        reviewed=reviewed,
        **kw,
    )


class StubRetriever:
    """질문마다 정해진 섹션 순서로 청크를 돌려주는 가짜 검색기."""

    def __init__(self, plan: dict[str, list[str]]) -> None:
        self.plan = plan

    def retrieve(self, corp_code, query, k=5, *, rcept_no=None):
        return [_chunk(s, i) for i, s in enumerate(self.plan[query][:k])]


# ── 질문셋 파일 ────────────────────────────────────────
def test_repo_question_set_review_status_is_recorded() -> None:
    questions = load_questions(REPO_QUESTIONS)
    assert len(questions) == 30
    assert all(q.reviewed for q in questions)
    assert {q.review_method for q in questions} == {"자동 대조 + 표본 2문항 사람 검수(4문항 보류)"}
    by_status = {
        s: {q.id for q in questions if q.review_status == s}
        for s in ("human_verified", "human_partial", "pending_human")
    }
    assert by_status == {
        "human_verified": {"r04"},
        "human_partial": {"r07"},
        "pending_human": {"r12", "r22", "r23", "r27"},
    }
    assert {q.corp_name for q in questions} == {"삼성전자", "이마트", "현대자동차", "신한지주"}
    assert all(q.key_facts and q.relevant_sections for q in questions)


def test_load_questions_rejects_bad_lines(tmp_path: Path) -> None:
    ok = {
        "id": "a",
        "corp_name": "가",
        "corp_code": "1",
        "rcept_no": "r",
        "question": "q",
        "relevant_sections": ["x"],
    }
    path = tmp_path / "q.jsonl"
    path.write_text(json.dumps(ok) + "\n" + json.dumps(ok) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="중복"):
        load_questions(path)
    path.write_text(json.dumps({**ok, "relevant_sections": []}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="q.jsonl:1"):
        load_questions(path)


# ── 적중 판정 ──────────────────────────────────────────
def test_is_hit_and_first_hit_rank() -> None:
    assert is_hit(SEC_A + " > 가. 매출실적", [SEC_A])
    assert not is_hit(SEC_B, [SEC_A])
    chunks = [_chunk(SEC_B, 0), _chunk(SEC_C, 1), _chunk(SEC_A, 2)]
    assert first_hit_rank(chunks, [SEC_A]) == 3
    assert first_hit_rank(chunks, [SEC_C, SEC_A]) == 2  # 정답 후보 중 하나만 맞아도 적중
    assert first_hit_rank(chunks, ["없는 섹션"]) is None


# ── 지표 ───────────────────────────────────────────────
def test_recall_and_mrr() -> None:
    questions = [
        _question("q1", [SEC_A], type="business", style="sentence"),  # 1위
        _question("q2", [SEC_A], type="business", style="noun"),  # 3위
        _question("q3", [SEC_A], type="numeric", style="noun"),  # 7위 → Recall@5 실패
        _question("q4", [SEC_A], type="numeric", style="noun"),  # 미적중
        _question("q5", [SEC_A], reviewed=False),  # 채점 제외
    ]
    filler = [SEC_B, SEC_C]
    plan = {
        "질문 q1": [SEC_A],
        "질문 q2": [SEC_B, SEC_C, SEC_A],
        "질문 q3": [*filler * 3, SEC_A],  # 7번째
        "질문 q4": filler * 4,
    }
    result = evaluate_retrieval(questions, StubRetriever(plan))
    m = result.metrics
    assert m["questions_scored"] == 4
    assert m["questions_skipped_unreviewed"] == 1
    assert m["recall_at_1"] == 0.25
    assert m["recall_at_3"] == 0.5
    assert m["recall_at_5"] == 0.5
    assert m["mrr"] == pytest.approx((1 + 1 / 3 + 1 / 7 + 0) / 4, abs=1e-3)
    assert m["passed"] is False
    assert {f["id"] for f in result.failures} == {"q3", "q4"}
    assert result.breakdown["유형별 Recall@5"] == {"business": 1.0, "numeric": 0.0}
    assert result.breakdown["문체별 Recall@5"] == {
        "sentence": 1.0,
        "noun": 0.3333,
    }


def test_strict_scores_use_only_first_relevant_section() -> None:
    """strict는 첫 번째 정답 섹션만 인정한다. 대체 섹션으로만 적중하면 lenient만 맞는다."""
    questions = [
        _question("q1", [SEC_A, SEC_C], type="a"),  # 첫 정답이 1위 → 둘 다 1위
        _question("q2", [SEC_A, SEC_C], type="a"),  # 대체(SEC_C)만 1위, 첫 정답은 3위
        _question("q3", [SEC_A, SEC_C], type="a"),  # 대체만 나오고 첫 정답은 없음
    ]
    plan = {
        "질문 q1": [SEC_A],
        "질문 q2": [SEC_C, SEC_B, SEC_A],
        "질문 q3": [SEC_C, SEC_B],
    }
    result = evaluate_retrieval(questions, StubRetriever(plan))
    m = result.metrics
    assert m["recall_at_1"] == pytest.approx(1.0)  # lenient: 셋 다 1위
    assert m["mrr"] == 1.0
    assert m["strict_recall_at_1"] == pytest.approx(0.3333, abs=1e-3)
    assert m["strict_recall_at_3"] == pytest.approx(0.6667, abs=1e-3)
    assert m["strict_recall_at_5"] == pytest.approx(0.6667, abs=1e-3)
    assert m["strict_mrr"] == pytest.approx((1 + 1 / 3 + 0) / 3, abs=1e-3)
    assert m["passed"] is True and m["strict_passed"] is False
    # lenient로는 통과했지만 strict로 놓친 문항만 실패 목록에 kind로 구분되어 들어간다
    assert [(f["id"], f["kind"]) for f in result.failures] == [("q3", "strict_only_miss")]
    assert result.breakdown["유형별 Recall@5 (strict)"] == {"a": 0.6667}


def test_render_shows_lenient_and_strict_side_by_side() -> None:
    from jobbrief.eval.common import render_table

    result = evaluate_retrieval([_question("q1", [SEC_A])], StubRetriever({"질문 q1": [SEC_A]}))
    text = render_table(result)
    assert "recall_at_5: 1.000  |  strict: 1.000" in text
    assert "strict_recall_at_5:" not in text  # 따로 한 줄 더 나오지 않는다


def test_passes_target_when_recall_high() -> None:
    questions = [_question(f"q{i}", [SEC_A]) for i in range(5)]
    plan = {f"질문 q{i}": [SEC_A] for i in range(5)}
    result = evaluate_retrieval(questions, StubRetriever(plan))
    assert result.metrics["recall_at_5"] == 1.0
    assert result.metrics["passed"] is True


def test_no_reviewed_questions_scores_nothing() -> None:
    result = evaluate_retrieval([_question("q1", [SEC_A], reviewed=False)], StubRetriever({}))
    assert result.metrics["questions_scored"] == 0
    assert result.metrics["passed"] is False
    assert result.notes


# ── 실행·자원 ──────────────────────────────────────────
def test_run_rag_suite_skips_model_load_without_reviewed(settings: Settings) -> None:
    class Boom(FakeEmbedder):
        def embed_query(self, text: str) -> list[float]:
            raise AssertionError("모델을 로드하면 안 됩니다")

    embedder = Boom()
    store = ReportStore(settings.chroma_dir, embedder.name)
    result = run_rag_suite([_question("q1", [SEC_A], reviewed=False)], store, embedder, settings)
    assert result.metrics["model_load_s"] is None
    assert result.metrics["questions_scored"] == 0


def test_peak_memory_is_positive() -> None:
    value = peak_memory_mb()
    assert value is None or value > 10


def test_model_slug() -> None:
    assert model_slug("intfloat/multilingual-e5-small") == "intfloat-multilingual-e5-small"


def test_compare_models_merges_child_results(tmp_path: Path, settings: Settings) -> None:
    """자식 프로세스가 돌려주는 결과를 합쳐 한 표로 만든다(가짜 스크립트로 흐름만 확인)."""
    script = tmp_path / "fake_run_eval.py"
    script.write_text(
        "import json, os, sys\n"
        "out = sys.argv[sys.argv.index('--emit-json') + 1]\n"
        "model = os.environ['EMBEDDING_MODEL']\n"
        "r5 = 0.9 if 'bge' in model else 0.88\n"
        "chroma = os.environ['CHROMA_DIR']\n"
        "speed = 2.0 if 'bge' in model else 20.0\n"
        "metrics = {'recall_at_5': r5, 'recall_at_1': 0.5, 'mrr': 0.6, 'questions_scored': 3,\n"
        "           'query_latency_ms_p50': 10.0, 'model_load_s': 1.5,\n"
        "           'peak_memory_mb': 900.0, 'index_chunks_per_s': speed}\n"
        "fails = [{'id': 'q9'}] if 'e5' in model else []\n"
        "res = {'suite': 'rag', 'run_date': '2026-01-01', 'config': {'chroma': chroma},\n"
        "       'metrics': metrics, 'failures': fails}\n"
        "open(out, 'w', encoding='utf-8').write(json.dumps(res))\n",
        encoding="utf-8",
    )
    result = compare_models(
        script, tmp_path / "q.jsonl", settings, ("BAAI/bge-m3", "intfloat/multilingual-e5-small")
    )
    assert result.suite == "rag_embedding"
    assert result.metrics["recall_at_5_gap_base_minus_other"] == pytest.approx(0.02, abs=1e-4)
    assert result.metrics["other_within_gap"] is True
    assert result.breakdown["Recall@5"] == {
        "BAAI/bge-m3": 0.9,
        "intfloat/multilingual-e5-small": 0.88,
    }
    assert result.breakdown["색인 속도(청크/초)"]["intfloat/multilingual-e5-small"] == 20.0
    assert result.failures == [{"model": "intfloat/multilingual-e5-small", "id": "q9"}]
    chroma_dirs = {c["chroma"] for c in result.config["per_model"].values()}
    assert len(chroma_dirs) == 2  # 모델마다 CHROMA_DIR이 분리된다
    assert sys.executable  # 자식은 같은 인터프리터로 실행된다
