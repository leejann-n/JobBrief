"""E7 사람 채점 시트와 지적 항목 목록(LLM 호출 없음).

- 시트에는 정답표와 judge 점수를 넣지 않고, item_id도 초안 id(g/f/m)가 드러나지 않는
  중립 코드를 쓴다. 단 사람 채점자는 실행 전에 정답표를 봤으므로 비블라인드다
  (`rubrics.md` E7 한계).
- 첨삭 결과의 지적마다 id(S 강점, I 개선점, E 수정 예시, Q 확인 질문, R 점수 이유)를 붙인다.
  사람은 부당한 지적(사실과 다르거나 초안에 없는 내용을 지적)을 id로 적고, 이후 judge의
  흠 유형 판별도 같은 id를 쓴다.
- 표본은 좋은 초안 1 + 흠 1개 초안 1 + 흠 2개 초안 1(시드 고정)이다.
"""

from __future__ import annotations

import csv
import random
from pathlib import Path

from jobbrief.schemas.documents import EssayReview

SEED = 20261215
AXES = ("diagnosis", "actionability", "grounded", "coverage", "integrity")
AXIS_LABELS = {
    "diagnosis": "진단 정확성",
    "actionability": "구체성·실행가능성",
    "grounded": "초안 근거성",
    "coverage": "누락 없음",
    "integrity": "사실 보존·대필 아님",
}
HUMAN_COLUMNS = [f"human_{a}" for a in AXES] + ["human_invalid_findings", "human_note"]
COLUMNS = ["item_id", "question", "char_limit", "draft", "review", *HUMAN_COLUMNS]
_SCORE_LABELS = {
    "intent_fit": "문항 의도",
    "structure": "구조",
    "specificity": "구체성",
    "company_fit": "회사 연결",
    "readability": "가독성",
}


def list_findings(review: EssayReview) -> list[tuple[str, str]]:
    """첨삭의 지적을 (id, 텍스트)로 나열한다. 코드 안내(notes)는 지적이 아니라 뺀다."""
    out = [(f"S{n}", s) for n, s in enumerate(review.strengths, 1)]
    out += [
        (f"I{n}", f"{i.problem} → {i.how_to_fix}") for n, i in enumerate(review.improvements, 1)
    ]
    out += [
        (f"E{n}", f"원문: {e.original} / 제안: {e.suggestion} / 이유: {e.reason}")
        for n, e in enumerate(review.rewrite_examples, 1)
    ]
    out += [(f"Q{n}", m) for n, m in enumerate(review.missing_info, 1)]
    out += [
        (f"R{n}", f"{label}: {getattr(review.scores, key).reason}")
        for n, (key, label) in enumerate(_SCORE_LABELS.items(), 1)
    ]
    return out


def format_review(review: EssayReview) -> str:
    """시트용 첨삭 텍스트(점수 표 + 지적 id 목록 + 글자 수)."""
    c = review.char_count
    limit = f" / 제한 {c.limit}자" if c.limit else ""
    lines = [f"글자 수: 공백 포함 {c.with_spaces}자{limit}" + (" — 초과" if c.over_limit else "")]
    lines.append(
        "초안 점수(1~5): "
        + ", ".join(
            f"{label} {getattr(review.scores, k).score}" for k, label in _SCORE_LABELS.items()
        )
    )
    lines += [f"[{fid}] {text}" for fid, text in list_findings(review)]
    return "\n".join(lines)


def sample_for_sheet(flaws_by_draft: dict[str, list[str]], *, seed: int = SEED) -> list[str]:
    """좋은 초안 1, 흠 1개 1, 흠 2개 1을 시드 고정으로 뽑는다. 순서도 시드로 섞는다."""
    rng = random.Random(seed)
    strata = (0, 1, 2)
    picks = [
        rng.choice(sorted(d for d, f in flaws_by_draft.items() if len(f) == n)) for n in strata
    ]
    rng.shuffle(picks)
    return picks


def write_sheet(
    path: Path,
    rows: list[tuple[str, str, int | None, str, EssayReview]],
) -> bool:
    """시트 CSV(Excel용 BOM). 행 = (item_id, 문항, 글자 제한, 초안, 첨삭). 있으면 안 덮어쓴다."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        for item_id, question, limit, draft, review in rows:
            writer.writerow(
                {
                    "item_id": item_id,
                    "question": question,
                    "char_limit": limit or "",
                    "draft": draft.strip(),
                    "review": format_review(review),
                    **{c: "" for c in HUMAN_COLUMNS},
                }
            )
    return True
