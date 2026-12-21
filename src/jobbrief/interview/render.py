"""면접 준비 결과 → 마크다운."""

from __future__ import annotations

from jobbrief.graph.experience_names import (
    experience_titles,
    name_experiences,
    with_experience_titles,
)
from jobbrief.graph.footnotes import citation_url
from jobbrief.schemas.citation import Citation
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import (
    CATEGORIES,
    CATEGORY_LABELS,
    DIFFICULTY_LABELS,
    AnswerReview,
    InterviewQuestion,
    InterviewResult,
)

SCORE_LABELS = {
    "answers_question": "질문 적합성",
    "specificity": "구체성",
    "company_link": "회사 연결성",
    "delivery": "전달력",
}
STAR_LABELS = {"situation": "상황(S)", "task": "과제(T)", "action": "행동(A)", "result": "결과(R)"}


def citation_link(c: Citation) -> str:
    """출처 한 개를 링크로 표기한다. 링크는 브리프 렌더와 같은 `citation_url`을 쓴다."""
    url = citation_url(c)
    if url:
        label = "사업보고서 " if c.source_type == "business_report" else ""
        return f"[{label}{c.title}]({url})"
    return f"{c.title} ({c.ref})"


def render_questions(result: InterviewResult, experiences: list[Experience]) -> str:
    """카테고리별 질문 목록: 의도, 좋은 답변 요소, 관련 경험·출처."""
    exps = experience_titles(experiences)
    result = with_experience_titles(result, exps)
    out = [f"# 예상 면접 질문 — {result.brief_id}", "", f"총 {len(result.questions)}개", ""]
    numbers = {q.id: n for n, q in enumerate(result.questions, start=1)}  # 화면의 "질문 N"
    for cat in CATEGORIES:
        items = [q for q in result.questions if q.category == cat]
        if not items:
            continue
        out += [f"## {CATEGORY_LABELS[cat]} ({len(items)})", ""]
        for q in items:
            out += _render_question(numbers[q.id], q, exps)
    if result.notes:
        out += ["## 참고", *[f"- {n}" for n in result.notes], ""]
    if result.errors:
        out += ["## 생성 중 문제", *[f"- {k}: {v}" for k, v in result.errors.items()], ""]
    return "\n".join(out)


def _render_question(number: int, q: InterviewQuestion, exps: dict[str, str]) -> list[str]:
    difficulty = DIFFICULTY_LABELS.get(q.difficulty, q.difficulty)
    out = [f"### 질문 {number} · 난이도 {difficulty} — {q.question}", f"- 의도: {q.intent}"]
    out += [f"- 좋은 답변 요소: {p}" for p in q.good_answer_points]
    if q.related.experience_ids:
        out.append("- 관련 경험: " + name_experiences(", ".join(q.related.experience_ids), exps))
    out += [f"- 출처: {citation_link(c)}" for c in q.related.citations]
    if q.related.essay_question_ids:
        out.append("- 관련 자소서 문항: " + ", ".join(q.related.essay_question_ids))
    out.append("")
    return out


def render_answer_review(
    review: AnswerReview,
    question: InterviewQuestion,
    experiences: list[Experience] | None = None,
) -> str:
    """답변 피드백: 분량, STAR, 점수, 개선 포인트, 구조 제안, 꼬리 질문.

    `experiences`를 주면 글 속 경험 ID를 제목으로 적는다.
    """
    if experiences is not None:
        titles = experience_titles(experiences)
        review = with_experience_titles(review, titles)
        question = with_experience_titles(question, titles)
    s = review.stats
    out = [
        f"# 답변 피드백 — {question.question}",
        "",
        f"분량: 공백 포함 {s.char_count}자, 예상 낭독 약 {s.seconds_min}~{s.seconds_max}초 "
        + ("(적정 범위)" if s.in_target_range else "(**적정 60~90초를 벗어남**)"),
        "",
    ]
    if review.star is not None:
        out += ["## STAR 점검", ""]
        for key, label in STAR_LABELS.items():
            item = getattr(review.star, key)
            out.append(f"- {'✓' if item.present else '✗'} {label}: {item.comment}")
        out.append("")
    out += ["## 점수 (1~5)", "", "| 항목 | 점수 | 근거 |", "|---|---|---|"]
    for key, label in SCORE_LABELS.items():
        sc = getattr(review.scores, key)
        out.append(f"| {label} | {sc.score} | {sc.reason.replace('|', '/')} |")
    out += ["", "## 개선 포인트"]
    out += [f"{n}. **{i.problem}** → {i.how_to_fix}" for n, i in enumerate(review.improvements, 1)]
    out += ["", "## 답변 구조 제안"]
    out += [f"{n}. {step}" for n, step in enumerate(review.structure_suggestion, 1)]
    out += ["", "## 예상 꼬리 질문", *[f"- {f}" for f in review.follow_ups]]
    if review.notes:
        out += ["", "## 참고", *[f"- {n}" for n in review.notes]]
    return "\n".join([*out, ""])
