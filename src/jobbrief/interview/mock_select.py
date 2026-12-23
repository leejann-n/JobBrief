"""모의 면접 질문 선택(D2): 예상 질문 세트에서 분류별로 균형 있게 뽑는다. LLM 호출 없음."""

from __future__ import annotations

from jobbrief.schemas.interview import CATEGORIES, InterviewQuestion

DEFAULT_COUNT = 5


def select_questions(
    questions: list[InterviewQuestion], n: int = DEFAULT_COUNT
) -> list[InterviewQuestion]:
    """분류(직무·인성·회사 이슈·자소서 기반·약점 검증) 순서로 한 개씩 돌려 가며 n개를 뽑는다.

    같은 분류 안에서는 세트에 저장된 순서를 따르고, 뽑은 뒤에는 세트의 원래 순서로 되돌려
    면접 순서가 입력이 같으면 늘 같게 한다. 질문이 n개보다 적으면 있는 만큼만 돌려준다.
    """
    if n < 1:
        raise ValueError("질문 수는 1 이상이어야 합니다")
    by_category = {c: [q for q in questions if q.category == c] for c in CATEGORIES}
    picked: list[InterviewQuestion] = []
    depth = 0
    while len(picked) < min(n, len(questions)):
        for category in CATEGORIES:
            pool = by_category[category]
            if depth < len(pool) and len(picked) < n:
                picked.append(pool[depth])
        depth += 1
    chosen = {q.id for q in picked}
    return [q for q in questions if q.id in chosen]
