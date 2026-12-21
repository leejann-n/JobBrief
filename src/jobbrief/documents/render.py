"""서류 준비 결과 → 마크다운."""

from __future__ import annotations

from jobbrief.documents.notes import question_notes
from jobbrief.graph.experience_names import DELETED, experience_titles, with_experience_titles
from jobbrief.graph.footnotes import Footnotes, footnote_lines, marks
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.documents import DocumentsResult, EssayReview
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.posting import EssayQuestion

LENGTH_STEP = 10  # 문단 권장 글자 수는 10자 단위

RUBRIC_LABEL = {
    "intent_fit": "문항 의도 부합",
    "structure": "두괄식·구조",
    "specificity": "구체성(수치·행동)",
    "company_fit": "회사·직무 연결",
    "readability": "문장 가독성",
}


def paragraph_target(ratio: int, limit: int | None) -> str:
    """문단 권장 분량(화면·마크다운 공용). 글자 수 제한이 있으면 글자 수, 없으면 비율 그대로."""
    if not limit:
        return f"권장 {ratio}%"
    chars = (ratio * limit // 100 + LENGTH_STEP // 2) // LENGTH_STEP * LENGTH_STEP
    return f"약 {chars}자"


def render_documents(
    result: DocumentsResult,
    questions: list[EssayQuestion],
    experiences: list[Experience],
    brief: JobBrief,
) -> str:
    """문항별로 해석 → 추천 소재 → 문단 개요를 묶어 보여준다. 출처는 각주 번호와 목록."""
    titles = experience_titles(experiences)
    result = with_experience_titles(result, titles)
    plan = result.material_plan
    interp = {i.question_id: i for i in result.interpretations}
    no_fit = {n.question_id: n for n in plan.no_fit_questions}
    from_posting = bool(brief.posting.essay_questions)
    notes = Footnotes(titles)
    outlines = {o.question_id: o for o in result.outlines}
    out = [f"# 서류 준비 — {result.brief_id}", ""]
    if plan.duplicate_warnings:
        out += ["> **경험 중복 경고**", *[f"> - {w}" for w in plan.duplicate_warnings], ""]
    for q in questions:
        limit = f" ({q.char_limit}자)" if q.char_limit else ""
        out += [f"## {q.id}{limit}. {q.text}", ""]
        cited = question_notes(brief, result, q.id, notes, from_posting=from_posting)
        if (i := interp.get(q.id)) is not None:
            out += ["### 문항 해석", f"- 출제 의도: {i.intent}{marks(cited.intent)}"]
            out += (
                [f"- 평가 역량: {', '.join(i.evaluated_competencies)}"]
                if i.evaluated_competencies
                else []
            )
            out += [f"- 좋은 답변이 보여줄 것: {x}" for x in i.what_good_answers_show]
            out += [f"- 함정: {x}" for x in i.pitfalls]
            out += [f"- 회사 연결: {h.hook}{marks(n)}" for h, n in cited.hooks]
            out.append("")
        out.append("### 추천 소재")
        if cited.materials:
            for rank, choice, numbers in cited.materials:
                label = titles.get(choice.experience_id, DELETED)
                out.append(f"- {rank}: **{label}** — {choice.reason}{marks(numbers)}")
                if choice.angle:
                    out.append(f"  - 강조할 측면: {choice.angle}")
        elif (n := no_fit.get(q.id)) is not None:
            out.append(f"- 쓸 만한 경험이 없습니다. {n.hint}".rstrip())
        else:
            out.append("- (소재 추천 없음)")
        out.append("")
        if (o := outlines.get(q.id)) is not None:
            out.append("### 문단 개요")
            for n, p in enumerate(o.paragraphs, start=1):
                out.append(f"{n}. **{p.role}** ({paragraph_target(p.ratio, q.char_limit)})")
                out += [f"   - {m}" for m in p.memo]
            if o.keywords_to_include:
                out.append(f"- 녹일 키워드: {', '.join(o.keywords_to_include)}")
            if o.opening_tip:
                out.append(f"- 첫 문장 방향: {o.opening_tip}")
            out += [f"- ⚠ {w}" for w in o.warnings]
            out.append("")
        elif f"outline:{q.id}" in result.errors:
            out += ["### 문단 개요", f"데이터 없음: {result.errors[f'outline:{q.id}']}", ""]
    if result.errors:
        out += ["## 생성 중 문제", *[f"- {k}: {v}" for k, v in result.errors.items()], ""]
    if notes.items:
        out += ["## 출처", "", *footnote_lines(notes), ""]
    return "\n".join(out)


def render_review(review: EssayReview, question: EssayQuestion) -> str:
    """첨삭 결과: 글자 수, 루브릭 점수, 잘된 점, 개선점, 문장 수정 예시."""
    c = review.char_count
    limit = f" / 제한 {c.limit}자" if c.limit else ""
    out = [
        f"# 첨삭 — {question.id}. {question.text}",
        "",
        f"글자 수: 공백 포함 {c.with_spaces}자 / 공백 제외 {c.without_spaces}자{limit}"
        + (f" — **{c.over_by}자 초과**" if c.over_limit else ""),
        "",
        "## 루브릭 점수 (1~5)",
        "",
        "| 항목 | 점수 | 근거 |",
        "|---|---|---|",
    ]
    for key, label in RUBRIC_LABEL.items():
        s = getattr(review.scores, key)
        out.append(f"| {label} | {s.score} | {s.reason.replace('|', '/')} |")
    out += ["", "## 잘된 점", *[f"- {s}" for s in review.strengths]]
    out += ["", "## 개선점"]
    out += [f"{n}. **{i.problem}** → {i.how_to_fix}" for n, i in enumerate(review.improvements, 1)]
    out += ["", "## 문장 수정 예시"]
    for ex in review.rewrite_examples:
        out += [f"- 원문: {ex.original}", f"  - 제안: {ex.suggestion}", f"  - 이유: {ex.reason}"]
    if review.missing_info:
        out += ["", "## 확인이 필요한 정보", *[f"- {m}" for m in review.missing_info]]
    if review.notes:
        out += ["", "## 참고", *[f"- {n}" for n in review.notes]]
    return "\n".join([*out, ""])
