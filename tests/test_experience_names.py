"""표시용 글의 경험 ID를 제목으로 바꾸기(외부 호출 없음)."""

from __future__ import annotations

import pytest

from jobbrief.graph.experience_names import name_experiences, with_experience_titles
from jobbrief.schemas.brief import GapItem, KeyPoint, KeyPoints

TITLES = {"exp-01": "산업공학과 학사", "exp-02": "불량 예측 프로젝트", "exp-03": "물류 인턴 개선"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("강점은 프로젝트(exp-02)입니다", "강점은 프로젝트(「불량 예측 프로젝트」)입니다"),
        ("exp-01, exp-02 경험", "「산업공학과 학사」, 「불량 예측 프로젝트」 경험"),
        ("exp-02의 내용", "「불량 예측 프로젝트」의 내용"),
        # 조사는 제목의 받침에 맞춘다
        ("exp-03는 좋고 exp-03를 쓰세요", "「물류 인턴 개선」은 좋고 「물류 인턴 개선」을 쓰세요"),
        ("exp-03와의 연결", "「물류 인턴 개선」과의 연결"),
        ("exp-02이 핵심", "「불량 예측 프로젝트」가 핵심"),
        ("exp-03로 답하세요", "「물류 인턴 개선」으로 답하세요"),
        ("exp-03이고 강점입니다", "「물류 인턴 개선」이고 강점입니다"),  # '이고'는 조사가 아니다
        ("exp-09 경험", "삭제된 경험 경험"),
        ("expo-2026 참가", "expo-2026 참가"),
    ],
)
def test_name_experiences(text: str, expected: str) -> None:
    assert name_experiences(text, TITLES) == expected


def test_text_fields_change_but_id_fields_stay() -> None:
    gap = GapItem(
        requirement="Python",
        strength="strong",
        evidence_experience_ids=["exp-02"],
        reasoning="exp-02 근거",
    )
    named = with_experience_titles([gap], TITLES)[0]
    assert named.reasoning == "「불량 예측 프로젝트」 근거"
    assert named.evidence_experience_ids == ["exp-02"]
    assert gap.reasoning == "exp-02 근거"  # 원본(저장 값)은 그대로


def test_unchanged_models_keep_which_fields_were_set() -> None:
    points = KeyPoints(fit=KeyPoint(text="exp-01 강점", basis=["gap:Python"]))
    named = with_experience_titles(points, TITLES)
    assert named.fit.text == "「산업공학과 학사」 강점"
    assert named.model_fields_set == {"fit"}
