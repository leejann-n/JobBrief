"""서류 준비 테스트: 문항 해석, 소재 추천, 개요, 첨삭, 그래프(FakeLLM, 외부 호출 없음)."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime

import pytest

from jobbrief.documents.context import build_brief_summary
from jobbrief.documents.interpret import (
    InterpretationIncompleteError,
    NoQuestionsError,
    interpret_questions,
)
from jobbrief.documents.materials import find_primary_duplicates, plan_materials
from jobbrief.documents.outline import (
    check_outline_format,
    design_outline,
    is_sentence_like,
    normalize_ratios,
)
from jobbrief.documents.render import render_documents, render_review
from jobbrief.documents.review import (
    QUOTE_NOTE_PREFIX,
    count_chars,
    limit_rewrite_examples,
    review_essay,
)
from jobbrief.graph.documents_graph import DocumentsDeps, make_documents_graph, run_documents
from jobbrief.llm.client import LLMOutputError
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.brief import GapItem, JobBrief, RiskItem
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.company import CompanySnapshot
from jobbrief.schemas.documents import (
    MaterialAssignment,
    MaterialChoice,
    OutlineParagraph,
    QuestionInterpretation,
    RewriteExample,
)
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.news import DisclosureItem, NewsDigest
from jobbrief.schemas.posting import EssayQuestion, PostingAnalysis

Q1 = EssayQuestion(id="q1", text="지원 동기", char_limit=700)
Q2 = EssayQuestion(id="q2", text="도전 경험", char_limit=1000)
EXPS = [
    Experience(id="exp-01", title="공정 불량 예측", skills=["Python"]),
    Experience(id="exp-02", title="물류 인턴"),
    Experience(id="exp-03", title="데이터 동아리"),
]
CITE = Citation(source_type="business_report", title="t", ref="2026:1:0")


def _brief(questions: list[EssayQuestion] | None = None) -> JobBrief:
    return JobBrief(
        id="b1",
        created_at=datetime(2026, 12, 11),
        posting=PostingAnalysis(
            company_name="가상전자",
            job_title="공정 분석",
            responsibilities=[],
            requirements=[],
            essay_questions=[Q1, Q2] if questions is None else questions,
            keywords=["수율"],
        ),
        company=CompanySnapshot(corp_code="1", available=True, summary="성장했습니다."),
        news=NewsDigest(requested_days=30),
        risks=[RiskItem(title="가격 경쟁", description="경쟁이 심합니다", citations=[CITE])],
        gaps=[
            GapItem(
                requirement="Python",
                strength="strong",
                reasoning="r",
                evidence_experience_ids=["exp-01"],
            )
        ],
        data_availability={},
    )


def _interp(qid: str, hooks: list[dict] | None = None) -> dict:
    return {
        "question_id": qid,
        "intent": "의도",
        "evaluated_competencies": ["역량"],
        "what_good_answers_show": ["x"],
        "pitfalls": ["y"],
        "company_hooks": hooks or [],
    }


def _llm(*payloads: dict) -> FakeLLMClient:
    return FakeLLMClient([json.dumps(p, ensure_ascii=False) for p in payloads])


# ── 회사 맥락 ──
def test_brief_summary_puts_report_items_first_and_labels_disclosure_titles() -> None:
    item = DisclosureItem(
        rcept_no="20261201000001", report_nm="유상증자결정", rcept_date=date(2026, 12, 1)
    )
    brief = _brief()
    brief.news = NewsDigest(requested_days=30, disclosures=[item])

    summary, titles = build_brief_summary(brief)

    assert "[공시 제목] 2026-12-01 유상증자결정" in summary
    assert summary.index("[리스크: 가격 경쟁]") < summary.index("[공시 제목]")
    assert "유상증자결정" in titles
    assert "뉴스" not in summary


# ── 문항 해석 ──
def test_interpret_filters_unknown_questions_and_unsourced_hooks() -> None:
    hooks = [
        {"hook": "가격 경쟁 대응", "source_title": "가격 경쟁"},
        {"hook": "출처 없는 이슈", "source_title": "브리프에 없는 제목"},
        {"hook": "라벨이 붙은 출처", "source_title": "리스크: 가격 경쟁"},
    ]
    llm = _llm({"interpretations": [_interp("q1", hooks), _interp("q2"), _interp("q9")]})
    result = interpret_questions(_brief(), llm=llm)
    assert [i.question_id for i in result] == ["q1", "q2"]
    assert [h.source_title for h in result[0].company_hooks] == ["가격 경쟁", "가격 경쟁"]


def test_interpret_retries_missing_question_once() -> None:
    llm = _llm({"interpretations": [_interp("q1")]}, {"interpretations": [_interp("q2")]})
    result = interpret_questions(_brief(), llm=llm)
    assert [i.question_id for i in result] == ["q1", "q2"]
    assert "빠졌습니다" in llm.calls[1][1]


def test_interpret_raises_when_still_missing() -> None:
    llm = _llm({"interpretations": [_interp("q1")]}, {"interpretations": []})
    with pytest.raises(InterpretationIncompleteError):
        interpret_questions(_brief(), llm=llm)


def test_interpret_requires_questions_from_posting_or_argument() -> None:
    with pytest.raises(NoQuestionsError):
        interpret_questions(_brief(questions=[]), llm=_llm())
    llm = _llm({"interpretations": [_interp("u1")]})
    custom = [EssayQuestion(id="u1", text="직접 입력한 문항")]
    assert (
        interpret_questions(_brief(questions=[]), llm=llm, questions=custom)[0].question_id == "u1"
    )


# ── 소재 추천 ──
def _choice(exp_id: str) -> dict:
    return {"experience_id": exp_id, "reason": "이유", "angle": "측면"}


def _interps() -> list[QuestionInterpretation]:
    return [QuestionInterpretation(**_interp("q1")), QuestionInterpretation(**_interp("q2"))]


def test_materials_validates_experience_ids() -> None:
    llm = _llm(
        {
            "assignments": [
                {"question_id": "q1", "primary": _choice("bogus"), "secondary": _choice("exp-02")},
                {"question_id": "q2", "primary": _choice("bogus"), "secondary": None},
            ],
            "duplicate_warnings": [],
            "no_fit_questions": [],
        }
    )
    plan = plan_materials(_interps(), EXPS, _brief(), llm=llm)
    q1 = plan.assignments[0]
    assert q1.primary.experience_id == "exp-02" and q1.secondary is None  # 2순위 승격
    assert [n.question_id for n in plan.no_fit_questions] == ["q2"]  # 유효한 소재가 없으면 no_fit


def test_materials_prompt_gets_korean_strength_labels() -> None:
    llm = _llm({"assignments": [], "duplicate_warnings": [], "no_fit_questions": []})
    plan_materials(_interps(), EXPS, _brief(), llm=llm)
    system, user = llm.calls[0]
    assert '"strength": "충족"' in user
    assert "strong" not in user and "partial" not in system + user


def test_find_primary_duplicates() -> None:
    a = [
        MaterialAssignment(
            question_id="q1", primary=MaterialChoice(experience_id="exp-01", reason="r")
        ),
        MaterialAssignment(
            question_id="q2", primary=MaterialChoice(experience_id="exp-01", reason="r")
        ),
        MaterialAssignment(
            question_id="q3", primary=MaterialChoice(experience_id="exp-02", reason="r")
        ),
    ]
    assert find_primary_duplicates(a) == {"exp-01": ["q1", "q2"]}


def _plan_payload(first: str, second: str) -> dict:
    return {
        "assignments": [
            {"question_id": "q1", "primary": _choice(first), "secondary": None},
            {"question_id": "q2", "primary": _choice(second), "secondary": None},
        ],
        "duplicate_warnings": [],
        "no_fit_questions": [],
    }


def test_materials_duplicate_primary_triggers_one_reallocation() -> None:
    llm = _llm(_plan_payload("exp-01", "exp-01"), _plan_payload("exp-01", "exp-02"))
    plan = plan_materials(_interps(), EXPS, _brief(), llm=llm)
    assert [a.primary.experience_id for a in plan.assignments] == ["exp-01", "exp-02"]
    assert plan.duplicate_warnings == []
    assert "exp-01: q1, q2" in llm.calls[1][1]  # 재요청에 중복 내용이 담긴다


def test_materials_remaining_duplicate_gets_code_warning() -> None:
    llm = _llm(_plan_payload("exp-01", "exp-01"), _plan_payload("exp-01", "exp-01"))
    plan = plan_materials(_interps(), EXPS, _brief(), llm=llm)
    assert len(llm.calls) == 2  # 재요청은 1회뿐
    assert any("exp-01" in w and "q1" in w and "q2" in w for w in plan.duplicate_warnings)


def test_materials_empty_experience_db_skips_llm() -> None:
    llm = _llm()
    plan = plan_materials(_interps(), [], _brief(), llm=llm)
    assert llm.calls == [] and [n.question_id for n in plan.no_fit_questions] == ["q1", "q2"]


# ── 개요 ──
def _para(role: str, memo: list[str], ratio: int) -> dict:
    return {"role": role, "memo": memo, "ratio": ratio}


def test_sentence_like_detection() -> None:
    assert is_sentence_like("저는 프로젝트를 이끌었습니다.")
    assert is_sentence_like("정확도를 높였다")
    assert not is_sentence_like("정확도 수치 제시")
    assert not is_sentence_like("팀장 역할과 연결")


def test_outline_format_warnings() -> None:
    clean = [
        OutlineParagraph(role="결론", memo=["지원 동기 한 줄 제시", "직무 연결 언급"], ratio=100)
    ]
    assert check_outline_format(clean) == []
    bad = [
        OutlineParagraph(
            role="본론",
            memo=[
                "저는 공정 불량 예측 프로젝트를 이끌며 정확도를 87%까지 끌어올렸습니다.",
                "성과를 달성했습니다.",
                "수치 제시",
            ],
            ratio=100,
        )
    ]
    warnings = check_outline_format(bad)
    assert len(warnings) == 1 and "완결 문장" in warnings[0]
    long_memo = [OutlineParagraph(role="본론", memo=["수치 제시 " * 12], ratio=100)]
    assert any("50자를 넘습니다" in w for w in check_outline_format(long_memo))


def test_ratio_normalization_sums_to_100() -> None:
    paras = [OutlineParagraph(role=str(i), memo=[], ratio=r) for i, r in enumerate([10, 30, 40])]
    assert sum(p.ratio for p in normalize_ratios(paras)) == 100
    zero = [
        OutlineParagraph(role="a", memo=[], ratio=0),
        OutlineParagraph(role="b", memo=[], ratio=0),
    ]
    assert [p.ratio for p in normalize_ratios(zero)] == [50, 50]


def test_design_outline_records_warnings_and_normalizes() -> None:
    llm = _llm(
        {
            "question_id": "q1",
            "paragraphs": [
                _para("결론", ["저는 지원했습니다."], 30),
                _para("행동", ["프로젝트 역할 언급"], 30),
            ],
            "keywords_to_include": ["수율", " "],
            "opening_tip": "방향",
        }
    )
    outline = design_outline(
        Q1, QuestionInterpretation(**_interp("q1")), EXPS[:1], _brief(), llm=llm
    )
    assert sum(p.ratio for p in outline.paragraphs) == 100
    assert outline.keywords_to_include == ["수율"]
    assert outline.warnings  # 문장형 종결 비율 경고


# ── 첨삭 ──
def test_count_chars_with_and_without_spaces() -> None:
    c = count_chars("가나 다\n라마  ", 5)
    # "가나 다\n라마" = 가·나·공백·다·줄바꿈·라·마 → 공백 포함 7자, 공백(줄바꿈 포함) 제외 5자
    assert (c.with_spaces, c.without_spaces) == (7, 5)
    assert c.over_limit and c.over_by == 2
    assert not count_chars("가나다", 3).over_limit and count_chars("가나다", None).limit is None


def _ex(original: str, suggestion: str = "더 나은 문장") -> RewriteExample:
    return RewriteExample(original=original, suggestion=suggestion, reason="이유")


def test_rewrite_examples_capped_validated_and_not_wholesale() -> None:
    draft = "첫째 문장입니다. 둘째 문장입니다. 셋째 문장입니다. 넷째 문장입니다."
    examples = [
        _ex("첫째 문장입니다."),
        _ex("초안에 없는 문장"),
        _ex("둘째  문장입니다."),  # 공백 차이는 허용
        _ex("셋째 문장입니다.", "가" * 201),  # 문단 재작성 수준
        _ex("넷째 문장입니다."),
    ]
    kept, notes = limit_rewrite_examples(examples, draft)
    assert [e.original for e in kept] == [
        "첫째 문장입니다.",
        "둘째  문장입니다.",
        "넷째 문장입니다.",
    ]
    assert len(notes) == 2

    many = [
        _ex("첫째 문장입니다."),
        _ex("둘째 문장입니다."),
        _ex("셋째 문장입니다."),
        _ex("넷째 문장입니다."),
    ]
    assert len(limit_rewrite_examples(many, draft)[0]) == 3


def _review_payload(score: int = 4, examples: list[dict] | None = None) -> dict:
    s = {"score": score, "reason": "근거"}
    return {
        "scores": {
            k: s for k in ("intent_fit", "structure", "specificity", "company_fit", "readability")
        },
        "strengths": ["좋음"],
        "improvements": [{"problem": "p", "how_to_fix": "h", "severity": "weak"}],
        "rewrite_examples": examples or [],
        "missing_info": [],
    }


def test_review_computes_chars_and_limits_examples() -> None:
    draft = "저는 불량 예측 모델을 만들었습니다. 정확도가 높았습니다."
    examples = [
        {
            "original": "정확도가 높았습니다.",
            "suggestion": "정확도 87%를 달성했습니다.",
            "reason": "수치",
        }
    ] * 5
    llm = _llm(_review_payload(examples=examples))
    review = review_essay(Q1, draft, 20, QuestionInterpretation(**_interp("q1")), _brief(), llm=llm)
    assert review.char_count.with_spaces == len(draft) and review.char_count.over_limit
    assert len(review.rewrite_examples) == 3
    assert any("초과" in n for n in review.notes)
    assert f"공백 포함 {len(draft)}자" in llm.calls[0][1]  # 글자 수는 코드가 계산해 프롬프트에 전달
    assert "문장 수정 예시" in render_review(review, Q1)


def test_review_rejects_out_of_range_score_and_empty_draft() -> None:
    interp = QuestionInterpretation(**_interp("q1"))
    with pytest.raises(LLMOutputError):
        review_essay(
            Q1, "초안", None, interp, _brief(), llm=_llm(_review_payload(6), _review_payload(6))
        )
    with pytest.raises(ValueError):
        review_essay(Q1, "  \n", None, interp, _brief(), llm=_llm())


def test_review_requires_severity_on_every_improvement() -> None:
    no_severity = {**_review_payload(), "improvements": [{"problem": "p", "how_to_fix": "h"}]}
    interp = QuestionInterpretation(**_interp("q1"))
    with pytest.raises(LLMOutputError):
        review_essay(Q1, "초안", None, interp, _brief(), llm=_llm(no_severity, no_severity))
    bad_value = {
        **_review_payload(),
        "improvements": [{"problem": "p", "how_to_fix": "h", "severity": "strong"}],
    }
    with pytest.raises(LLMOutputError):
        review_essay(Q1, "초안", None, interp, _brief(), llm=_llm(bad_value, bad_value))


def test_quote_removal_note_is_kept_in_log_and_file(caplog: pytest.LogCaptureFixture) -> None:
    payload = {**_review_payload(), "strengths": ['"초안에 없는 문장을 요약해 인용합니다"']}
    interp = QuestionInterpretation(**_interp("q1"))
    with caplog.at_level(logging.WARNING):
        review = review_essay(Q1, "초안입니다.", None, interp, _brief(), llm=_llm(payload))

    assert any(n.startswith(QUOTE_NOTE_PREFIX) for n in review.notes)
    assert QUOTE_NOTE_PREFIX in caplog.text
    assert QUOTE_NOTE_PREFIX in render_review(review, Q1)


def test_review_strips_unverbatim_quotes_and_drops_examples_losing_company_terms() -> None:
    draft = "저는 가상전자 공정 분석 직무에 지원합니다. 불량 원인을 찾아 불량을 줄였습니다."
    payload = _review_payload(
        examples=[
            {  # 회사명·직무명이 제안에서 사라짐 → 제거
                "original": "저는 가상전자 공정 분석 직무에 지원합니다.",
                "suggestion": "불량 경험을 살려 지원합니다.",
                "reason": "이유",
            },
            {  # 유지
                "original": "불량 원인을 찾아 불량을 줄였습니다.",
                "suggestion": "불량 원인을 찾아 불량률을 줄였습니다.",
                "reason": "이유",
            },
        ]
    )
    payload["strengths"] = [
        '"초안에 없는 문장을 요약해 인용합니다"',
        '"불량 원인을 찾아 불량을 줄였습니다"',
    ]
    payload["improvements"] = [
        {
            "problem": "p",
            "how_to_fix": '"새로 제안하는 문장 예시입니다"를 넣으세요',
            "severity": "missing",
        }
    ]
    llm = _llm(payload)
    review = review_essay(
        Q1, draft, None, QuestionInterpretation(**_interp("q1")), _brief(), llm=llm
    )
    assert [e.original for e in review.rewrite_examples] == ["불량 원인을 찾아 불량을 줄였습니다."]
    assert review.strengths[0] == "초안에 없는 문장을 요약해 인용합니다"  # 따옴표 기호만 제거
    assert review.strengths[1] == '"불량 원인을 찾아 불량을 줄였습니다"'  # 원문 인용은 그대로
    assert (
        '"새로 제안하는 문장 예시입니다"' in review.improvements[0].how_to_fix
    )  # 제안 문구는 그대로
    assert review.improvements[0].severity == "missing"
    assert any("가상전자" in n and "수정 예시를 제거" in n for n in review.notes)
    assert any("따옴표" in n and "1곳" in n for n in review.notes)


def test_strip_response_quotes_does_not_mutate_the_raw_response() -> None:
    from jobbrief.documents.review import _Response, strip_response_quotes

    raw = _Response.model_validate(
        {**_review_payload(), "strengths": ['"초안에 없는 문장을 요약해 인용합니다"']}
    )
    cleaned, removed = strip_response_quotes(raw, "초안 본문입니다")
    assert removed == 1 and cleaned.strengths == ["초안에 없는 문장을 요약해 인용합니다"]
    assert raw.strengths == ['"초안에 없는 문장을 요약해 인용합니다"']  # 평가가 기록한 원응답 보존


# ── 그래프 ──
KEYS = {
    "대기업·금융권 서류 평가 경험이 많은 자소서 코치": json.dumps(
        {"interpretations": [_interp("q1"), _interp("q2")]}, ensure_ascii=False
    ),
    "지원자의 경험을 자소서 문항에 배분하는 코치": json.dumps(
        _plan_payload("exp-01", "exp-02"), ensure_ascii=False
    ),
    "자소서의 뼈대를 함께 짜는 코치": json.dumps(
        {
            "question_id": "x",
            "paragraphs": [_para("결론", ["지원 동기 제시"], 100)],
            "keywords_to_include": [],
            "opening_tip": "",
        },
        ensure_ascii=False,
    ),
}


def test_graph_runs_interpret_materials_outline() -> None:
    llm = FakeLLMClient(KEYS)
    events: list[str] = []
    deps = DocumentsDeps(llm=llm, on_event=lambda e: events.append(f"{e.node}:{e.status}"))
    result = run_documents(make_documents_graph(deps), _brief(), EXPS)
    assert [i.question_id for i in result.interpretations] == ["q1", "q2"]
    assert [o.question_id for o in result.outlines] == ["q1", "q2"]  # 질문 ID는 코드가 부여
    assert result.errors == {} and len(llm.calls) == 4
    assert events[0] == "interpret_questions:start" and events[-1] == "design_outline:done"
    md = render_documents(result, _brief().posting.essay_questions, EXPS, _brief())
    assert "**공정 불량 예측**" in md and "exp-01" not in md and "문단 개요" in md


def test_graph_isolates_outline_failure(caplog: pytest.LogCaptureFixture) -> None:
    bad = {**KEYS, "자소서의 뼈대를 함께 짜는 코치": "not json"}
    with caplog.at_level(logging.ERROR):
        result = run_documents(
            make_documents_graph(DocumentsDeps(llm=FakeLLMClient(bad))), _brief(), EXPS
        )
    assert result.outlines == [] and set(result.errors) == {"outline:q1", "outline:q2"}
    assert len(result.interpretations) == 2  # 앞 단계 결과는 유지


def test_graph_interpret_failure_is_fatal() -> None:
    with pytest.raises(NoQuestionsError):
        run_documents(
            make_documents_graph(DocumentsDeps(llm=FakeLLMClient(KEYS))), _brief(questions=[]), EXPS
        )
