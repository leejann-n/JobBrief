"""면접 준비 테스트: 질문 생성, 답변 피드백, 모의 면접, 그래프(FakeLLM, 외부 호출 없음)."""

from __future__ import annotations

import json
import re
from datetime import date, datetime

import pytest

from jobbrief.graph.interview_graph import InterviewDeps, make_interview_graph, run_interview
from jobbrief.interview.mock import MockSession
from jobbrief.interview.questions import (
    QuestionGenerationError,
    gap_probe_targets,
    generate_questions,
    question_similarity,
    target_counts,
)
from jobbrief.interview.render import citation_link, render_answer_review, render_questions
from jobbrief.interview.review import answer_stats, check_structure, review_answer
from jobbrief.llm.client import LLMOutputError
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.brief import GapItem, JobBrief, RiskItem
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.company import CompanySnapshot
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import (
    CATEGORIES,
    InterviewQuestion,
    InterviewRelated,
    InterviewResult,
)
from jobbrief.schemas.news import DisclosureItem, NewsDigest
from jobbrief.schemas.posting import EssayQuestion, PostingAnalysis

NEWS = Citation(source_type="news", title="HBM 증설 발표", ref="https://news.example/1")
REPORT = Citation(source_type="business_report", title="위험관리", ref="2026:2:0")
DISC = Citation(
    source_type="disclosure", title="유상증자결정", ref="20261201000001", date="2026-12-01"
)
DISC_ITEM = DisclosureItem(rcept_no=DISC.ref, report_nm=DISC.title, rcept_date=date(2026, 12, 1))
EXPS = [Experience(id="exp-01", title="공정 불량 예측"), Experience(id="exp-02", title="물류 인턴")]


def _gap(name: str, strength: str) -> GapItem:
    return GapItem(requirement=name, strength=strength, reasoning="r", suggestion="s")


def _brief(gaps: list[GapItem] | None = None, with_sources: bool = True) -> JobBrief:
    disclosures = [DISC_ITEM] if with_sources else []
    risks = (
        [RiskItem(title="가격 경쟁", description="경쟁이 심합니다", citations=[REPORT])]
        if with_sources
        else []
    )
    return JobBrief(
        id="b1",
        created_at=datetime(2026, 12, 11),
        posting=PostingAnalysis(
            company_name="가상전자",
            job_title="공정 분석",
            responsibilities=[],
            requirements=[],
            essay_questions=[EssayQuestion(id="q2", text="도전 경험", char_limit=1000)],
            keywords=["수율"],
        ),
        company=CompanySnapshot(corp_code="1", available=True, summary="성장했습니다."),
        news=NewsDigest(disclosures=disclosures, requested_days=30),
        risks=risks,
        gaps=gaps
        if gaps is not None
        else [_gap("Python", "strong"), _gap("Tableau", "none"), _gap("영어 회화", "partial")],
        data_availability={},
    )


def _raw(category: str, text: str, refs: list[str] | None = None, **related) -> dict:
    return {
        "category": category,
        "question": text,
        "intent": "의도",
        "good_answer_points": ["요소"],
        "related": {"source_refs": refs or [], **related},
        "difficulty": "medium",
    }


def _full_set() -> list[dict]:
    """카테고리당 3개씩 서로 다른 15개."""
    topics = {
        "job": [
            "웨이퍼 수율을 높이려면 어떤 지표를 보시겠습니까",
            "이상 탐지 모델의 과적합을 어떻게 막나요",
            "결측치가 많은 로그는 어떻게 다루나요",
        ],
        "behavioral": [
            "팀 갈등을 해결한 경험을 말해 주세요",
            "가장 크게 실패했던 순간은 언제였나요",
            "마감 압박 속 우선순위는 어떻게 정하나요",
        ],
        "company_issue": [
            "HBM 증설 소식이 직무에 주는 영향은 무엇입니까",
            "업계 가격 경쟁 속 데이터 분석의 역할은요",
            "최근 투자 확대가 신입에게 요구하는 역량은요",
        ],
        "essay_based": [
            "자소서의 불량 예측 프로젝트에서 본인 기여는 무엇인가요",
            "정확도 87%는 어떻게 검증하셨나요",
            "팀장으로서 가장 어려웠던 결정은 무엇인가요",
        ],
        "gap_probe": [
            "Tableau 경험이 없는데 시각화는 어떻게 하실 건가요",
            "영어 자료를 읽고 소통할 때 어떻게 보완하실 건가요",
            "Tableau 대신 쓸 수 있는 도구를 설명해 보세요",
        ],
    }
    out = []
    for cat, texts in topics.items():
        for t in texts:
            refs = [REPORT.ref] if cat == "company_issue" else []
            out.append(_raw(cat, t, refs, experience_ids=["exp-01"]))
    return out


def _llm(*payloads: dict) -> FakeLLMClient:
    return FakeLLMClient([json.dumps(p, ensure_ascii=False) for p in payloads])


# ── 질문 생성 ──
def test_generates_n_per_category_with_sequential_ids() -> None:
    result = generate_questions(_brief(), EXPS, llm=_llm({"questions": _full_set()}))
    assert len(result.questions) == 15
    for cat in CATEGORIES:
        assert sum(q.category == cat for q in result.questions) == 3
    assert [q.id for q in result.questions] == [f"iq-{i:02d}" for i in range(1, 16)]
    # 가짜 질문에는 경험에 없는 낱말(HBM·87%·Tableau)이 있어 전제 경고만 남는다
    assert [n for n in result.notes if "전제" not in n] == []


def test_llm_gets_korean_strength_labels_not_internal_values() -> None:
    llm = _llm({"questions": _full_set()})
    generate_questions(_brief(), EXPS, llm=llm)
    system, user = llm.calls[0]
    assert '"strength": "부족"' in user and '"strength": "일부"' in user
    assert "partial" not in system + user and "none" not in user


def test_question_call_leaves_room_for_thinking_tokens() -> None:
    """보이는 JSON 약 5천 토큰에 추론 토큰이 더해져 8192에서 잘린 적이 있다."""

    class _Recorder(FakeLLMClient):
        limits: list[int] = []

        def complete_json(self, system, user, schema, **kw):
            self.limits.append(kw.get("max_tokens"))
            return super().complete_json(system, user, schema, **kw)

    llm = _Recorder([json.dumps({"questions": _full_set()}, ensure_ascii=False)])
    generate_questions(_brief(), EXPS, llm=llm)
    assert llm.limits == [16000]


def test_company_issue_includes_citation_and_drops_unsourced() -> None:
    raws = _full_set()
    raws[6] = _raw("company_issue", "출처 없이 만든 이슈 질문입니다", ["http://bogus"])
    llm = _llm({"questions": raws}, {"questions": []})
    result = generate_questions(_brief(), EXPS, llm=llm)
    company = [q for q in result.questions if q.category == "company_issue"]
    assert len(company) == 2
    assert all(q.related.citations and q.related.citations[0].ref == REPORT.ref for q in company)
    assert any("출처가 없는 회사 이슈" in n for n in result.notes)
    assert any("회사 이슈 질문을 1개 덜" in n for n in result.notes)


def test_shortfall_is_requested_once_and_filled() -> None:
    raws = _full_set()
    first = [r for r in raws if r["category"] != "job"] + raws[:1]
    llm = _llm(
        {"questions": first},
        {
            "questions": [
                _raw("job", "새 직무 질문 하나", None),
                _raw("job", "클린룸 운영 시 데이터 관리 기준은", None),
            ]
        },
    )
    result = generate_questions(_brief(), EXPS, llm=llm)
    assert sum(q.category == "job" for q in result.questions) == 3
    assert len(llm.calls) == 2
    assert "job 2개" in llm.calls[1][1]
    assert "이미 만든 질문" in llm.calls[1][1]


def test_excess_questions_are_truncated() -> None:
    raws = _full_set() + [_raw("behavioral", "전혀 다른 주제의 추가 인성 질문입니다 리더십은")]
    result = generate_questions(_brief(), EXPS, llm=_llm({"questions": raws}))
    assert sum(q.category == "behavioral" for q in result.questions) == 3


def test_gap_probe_only_for_partial_or_none() -> None:
    brief = _brief(gaps=[_gap("Python", "strong"), _gap("SQL", "strong")])
    assert gap_probe_targets(brief) == []
    assert target_counts(3, True, [])["gap_probe"] == 0
    raws = [r for r in _full_set() if r["category"] != "gap_probe"]
    raws.append(_raw("gap_probe", "강한 역량인데도 지어낸 약점 질문입니다"))
    llm = _llm({"questions": raws})
    result = generate_questions(brief, EXPS, llm=llm)
    assert not [q for q in result.questions if q.category == "gap_probe"]
    assert "보완할 약점이 없어" in " ".join(result.notes)
    assert "gap_probe 0개" in llm.calls[0][1]
    assert len(llm.calls) == 1  # 목표가 0인 카테고리는 재요청하지 않는다


def test_gap_probe_target_limited_by_gap_count() -> None:
    assert [g.requirement for g in gap_probe_targets(_brief())] == ["Tableau", "영어 회화"]
    one = [_gap("Tableau", "none")]
    assert target_counts(3, True, one)["gap_probe"] == 2
    assert target_counts(3, True, [_gap("a", "none"), _gap("b", "partial")])["gap_probe"] == 3


def test_no_sources_means_no_company_issue() -> None:
    brief = _brief(with_sources=False)
    raws = [r for r in _full_set() if r["category"] != "company_issue"]
    result = generate_questions(brief, EXPS, llm=_llm({"questions": raws}))
    assert not [q for q in result.questions if q.category == "company_issue"]
    assert any("리스크·사업 방향·공시가 없어" in n for n in result.notes)


def test_duplicate_questions_are_removed() -> None:
    raws = _full_set()
    raws.insert(1, _raw("job", "웨이퍼 수율을 높이려면 어떤 지표를 보시겠습니까?"))
    llm = _llm({"questions": raws})
    result = generate_questions(_brief(), EXPS, llm=llm)
    texts = [q.question for q in result.questions]
    assert len(texts) == len(set(texts)) == 15
    assert any("비슷한 질문" in n for n in result.notes)


def test_similarity_flags_paraphrases_not_distinct() -> None:
    same = question_similarity(
        "Tableau 경험이 없는데 시각화는 어떻게 하실 건가요?",
        "Tableau 경험이 없는데 시각화는 어떻게 하실 건가요",
    )
    para = question_similarity(
        "Tableau 경험이 없는데 데이터 시각화는 어떻게 하실 건가요",
        "Tableau 경험이 없는데 시각화는 어떻게 하실 건가요",
    )
    other = question_similarity(
        "팀 갈등을 해결한 경험을 말해 주세요", "웨이퍼 수율 지표는 무엇인가요"
    )
    assert same == 1.0 and para >= 0.5 and other < 0.2


def test_unknown_experience_and_essay_ids_are_dropped() -> None:
    raws = _full_set()
    raws[9] = _raw(
        "essay_based",
        "자소서 속 프로젝트의 본인 기여를 설명하세요",
        None,
        experience_ids=["exp-01", "exp-99"],
        essay_question_ids=["q2", "q9"],
    )
    result = generate_questions(_brief(), EXPS, {"q2": "초안"}, llm=_llm({"questions": raws}))
    q = next(x for x in result.questions if x.question.startswith("자소서 속"))
    assert q.related.experience_ids == ["exp-01"]
    assert q.related.essay_question_ids == ["q2"]


def test_raises_when_nothing_generated() -> None:
    with pytest.raises(QuestionGenerationError):
        generate_questions(_brief(), EXPS, llm=_llm({"questions": []}, {"questions": []}))


# ── 답변 피드백 ──
def _review_payload(**over) -> dict:
    base = {
        "star": {
            k: {"present": True, "comment": "c"} for k in ("situation", "task", "action", "result")
        },
        "scores": {
            k: {"score": 3, "reason": "r"}
            for k in ("answers_question", "specificity", "company_link", "delivery")
        },
        "improvements": [
            {"problem": "p1", "how_to_fix": "f1"},
            {"problem": "p2", "how_to_fix": "f2"},
        ],
        "structure_suggestion": ["상황 한 줄", "행동과 수치", "결과와 회사 연결"],
        "follow_ups": ["꼬리 하나", "꼬리 둘"],
    }
    return {**base, **over}


QUESTION = InterviewQuestion(
    id="iq-01",
    category="behavioral",
    question="팀 프로젝트에서 본인의 역할은 무엇이었나요",
    intent="역할 확인",
    related=InterviewRelated(citations=[DISC]),
)


def test_answer_stats_uses_300_to_350_chars_per_minute() -> None:
    s = answer_stats("가" * 350)
    assert (s.seconds_min, s.seconds_max) == (60, 70)
    assert s.in_target_range
    short = answer_stats("가" * 100)
    assert (short.seconds_min, short.seconds_max) == (17, 20) and not short.in_target_range
    assert not answer_stats("가" * 700).in_target_range


def test_review_answer_trims_and_passes_stats_to_prompt() -> None:
    payload = _review_payload(
        improvements=[{"problem": f"p{i}", "how_to_fix": "f"} for i in range(6)],
        follow_ups=["a", "b", "c"],
    )
    llm = _llm(payload)
    review = review_answer(QUESTION, "가" * 350, _brief(), EXPS, llm=llm)
    assert len(review.improvements) == 4 and len(review.follow_ups) == 2
    assert review.stats.char_count == 350
    assert "예상 낭독 시간 약 60~70초" in llm.calls[0][1]
    assert DISC.title in llm.calls[0][1]
    assert any("4개까지" in n for n in review.notes)


def test_review_star_may_be_null() -> None:
    review = review_answer(QUESTION, "답변", _brief(), EXPS, llm=_llm(_review_payload(star=None)))
    assert review.star is None


def test_review_rejects_empty_answer_and_bad_scores() -> None:
    with pytest.raises(ValueError):
        review_answer(QUESTION, "  \n", _brief(), EXPS, llm=_llm())
    bad = _review_payload()
    bad["scores"]["delivery"]["score"] = 9
    with pytest.raises(LLMOutputError):  # 재시도 후에도 점수 범위 오류
        review_answer(QUESTION, "답변", _brief(), EXPS, llm=_llm(bad, bad))


def test_review_requires_two_follow_ups_with_retry() -> None:
    llm = _llm(_review_payload(follow_ups=["하나뿐"]), _review_payload())
    review = review_answer(QUESTION, "답변", _brief(), EXPS, llm=llm)
    assert len(review.follow_ups) == 2 and len(llm.calls) == 2


def test_structure_check_flags_answer_like_text() -> None:
    assert check_structure(["상황 설명", "행동과 수치"]) == []
    flagged = check_structure(
        ["저는 프로젝트에서 전처리를 맡아 결측치를 처리했습니다.", "정확도를 87%로 높였습니다."]
    )
    assert flagged


# ── 그래프 / 렌더 ──
def test_graph_runs_and_renders_links() -> None:
    llm = _llm({"questions": _full_set()})
    graph = make_interview_graph(InterviewDeps(llm=llm))
    result = run_interview(graph, _brief(), EXPS)
    assert len(result.questions) == 15 and not result.errors
    md = render_questions(result, EXPS)
    assert f"[사업보고서 {REPORT.title}](https://dart.fss.or.kr/dsaf001/main.do?rcpNo=2026)" in md
    assert "「공정 불량 예측」" in md and "exp-01" not in md


def test_graph_propagates_critical_failure() -> None:
    graph = make_interview_graph(InterviewDeps(llm=_llm({"questions": []}, {"questions": []})))
    with pytest.raises(QuestionGenerationError):
        run_interview(graph, _brief(), EXPS)


def test_render_answer_review_shows_overrun() -> None:
    review = review_answer(QUESTION, "가" * 100, _brief(), EXPS, llm=_llm(_review_payload()))
    md = render_answer_review(review, QUESTION)
    assert "적정 60~90초를 벗어남" in md and "꼬리 하나" in md
    assert md.startswith(f"# 답변 피드백 — {QUESTION.question}\n") and "iq-" not in md


def test_question_markdown_uses_screen_numbering_not_internal_ids() -> None:
    questions = [
        InterviewQuestion(id="iq-01", category="job", question="가?", difficulty="easy"),
        InterviewQuestion(id="iq-02", category="job", question="나?", difficulty="medium"),
        InterviewQuestion(id="iq-03", category="behavioral", question="다?", difficulty="hard"),
    ]
    md = render_questions(InterviewResult(brief_id="b1", questions=questions), EXPS)

    assert "### 질문 1 · 난이도 쉬움 — 가?" in md
    assert "### 질문 2 · 난이도 보통 — 나?" in md
    assert "### 질문 3 · 난이도 어려움 — 다?" in md
    assert not re.search(r"iq-\d|\[(easy|medium|hard)\]", md)


# ── 모의 면접 ──
def _questions() -> list[InterviewQuestion]:
    return [
        InterviewQuestion(id=f"iq-0{i}", category="job", question=f"준비 질문 {i}") for i in (1, 2)
    ]


def _move(action: str, utterance: str = "") -> dict:
    return {"action": action, "utterance": utterance, "target_weakness": "수치"}


def test_mock_caps_follow_ups_at_two() -> None:
    llm = _llm(*[_move("follow_up", f"꼬리 {i}") for i in range(1, 5)])
    session = MockSession(_brief(), _questions(), llm=llm)
    assert session.start().text == "준비 질문 1"
    assert session.answer("답1").kind == "follow_up"
    assert session.answer("답2").kind == "follow_up"
    third = session.answer("답3")  # 상한 도달: LLM이 또 꼬리 질문을 해도 다음 질문으로
    assert third.kind == "question" and third.text == "준비 질문 2"
    assert session.answer("답4").text == "꼬리 4"  # 새 질문에서는 꼬리 질문 횟수 초기화


def test_mock_ends_after_last_question() -> None:
    llm = _llm(_move("next_question"))
    session = MockSession(_brief(), _questions()[:1], llm=llm)
    session.start()
    assert session.answer("답") is None and session.finished
    with pytest.raises(RuntimeError):
        session.answer("또")


def test_mock_summary_aggregates_reviews() -> None:
    llm = _llm(_move("follow_up", "꼬리"), _move("end"), _review_payload())
    session = MockSession(_brief(), _questions(), llm=llm)
    session.start()
    session.answer("첫 답변")
    assert session.answer("꼬리 답변") is None
    summary = session.summarize(EXPS)
    assert summary.answered == 1 and summary.follow_ups_asked == 1
    assert summary.average_scores["delivery"] == 3.0
    assert "첫 답변\n꼬리 답변" in llm.calls[2][1]


def _report_only_set() -> list[dict]:
    """회사 이슈 3개가 모두 사업보고서 출처만 가진 15개."""
    raws = [r for r in _full_set() if r["category"] != "company_issue"]
    for t in (
        "가격 경쟁에 대한 대응은",
        "위험관리 체계에서 분석의 역할은",
        "투자 기조와 직무의 접점은",
    ):
        raws.append(_raw("company_issue", t, [REPORT.ref]))
    return raws


def test_disclosure_only_company_issue_is_replaced_when_report_sources_exist() -> None:
    first = _report_only_set()
    first[-1] = _raw("company_issue", "증자 배경을 어떻게 보십니까", [DISC.ref])
    again = _raw("company_issue", "투자 기조와 직무의 접점은", [REPORT.ref, DISC.ref])
    llm = _llm({"questions": first}, {"questions": [again]})
    result = generate_questions(_brief(), EXPS, llm=llm)
    company = [q for q in result.questions if q.category == "company_issue"]
    assert len(company) == 3 and len(llm.calls) == 2
    assert all(REPORT in q.related.citations for q in company)
    assert any("사업보고서 근거가 없는" in n for n in result.notes)


def test_disclosure_only_company_issue_is_allowed_without_report_sources() -> None:
    brief = _brief()
    brief.risks = []
    raws = [r for r in _full_set() if r["category"] != "company_issue"]
    for t in ("증자 배경을 어떻게 보십니까", "자금 조달이 직무에 주는 영향은", "공시를 본 소감은"):
        raws.append(_raw("company_issue", t, [DISC.ref]))
    result = generate_questions(brief, EXPS, llm=_llm({"questions": raws}))
    assert sum(q.category == "company_issue" for q in result.questions) == 3


def test_sources_are_labelled_with_report_sources_first() -> None:
    llm = _llm({"questions": _full_set()})
    generate_questions(_brief(), EXPS, llm=llm)
    prompt = llm.calls[0][1]
    report = prompt.index(f"[{REPORT.ref}] (사업보고서) {REPORT.title}")
    assert report < prompt.index(f"[{DISC.ref}] (공시 제목) {DISC.title}")
    assert "뉴스" not in prompt


def test_citation_link_uses_dart_viewer_for_business_report() -> None:
    report = Citation(source_type="business_report", title="위험관리", ref="20260310002820:9:10")
    assert citation_link(report) == (
        "[사업보고서 위험관리](https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20260310002820)"
    )
    assert citation_link(NEWS) == "[HBM 증설 발표](https://news.example/1)"


def test_interview_result_roundtrip() -> None:
    result = InterviewResult(brief_id="b1", questions=_questions())
    assert InterviewResult.model_validate_json(result.model_dump_json()) == result
