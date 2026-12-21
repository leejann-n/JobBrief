"""첨삭 출력의 결정론적 보정(따옴표 정리, 회사명·직무명 보존) 단위 테스트(외부 호출 없음)."""

from __future__ import annotations

from jobbrief.documents.checks import (
    lost_terms,
    protected_terms,
    quotes_in,
    squash,
    strip_unverbatim_quotes,
)

DRAFT = "저는 불량 예측 모델을 만들었습니다. 정확도가 높았습니다."


def test_quotes_in_skips_short_and_splits_ellipsis() -> None:
    assert quotes_in('"두괄식" 문제') == []
    assert quotes_in('"저는 불량 예측 모델을 만들었습니다 … 정확도가 높았습니다"') == [
        "저는 불량 예측 모델을 만들었습니다",
        "정확도가 높았습니다",
    ]


def test_strip_keeps_verbatim_and_removes_marks_of_summaries() -> None:
    kept, n = strip_unverbatim_quotes('"불량 예측 모델을 만들었습니다"라고 쓴 점이 좋습니다', DRAFT)
    assert (kept, n) == ('"불량 예측 모델을 만들었습니다"라고 쓴 점이 좋습니다', 0)
    text, n = strip_unverbatim_quotes('"경험 → 회사 → 목표"의 흐름을 만드세요', DRAFT)
    assert (text, n) == ("경험 → 회사 → 목표의 흐름을 만드세요", 1)


def test_strip_ignores_short_terms_and_handles_curly_and_whitespace() -> None:
    assert strip_unverbatim_quotes("'두괄식'이 아닙니다", DRAFT) == ("'두괄식'이 아닙니다", 0)
    assert (
        strip_unverbatim_quotes("“저는불량 예측모델을 만들었습니다”", DRAFT)[1] == 0
    )  # 공백 차이 무시
    assert strip_unverbatim_quotes("“지어낸 문장을 인용했습니다”", DRAFT) == (
        "지어낸 문장을 인용했습니다",
        1,
    )


def test_strip_removes_marks_of_whole_quote_when_any_fragment_is_missing() -> None:
    quoted = '"저는 불량 예측 모델을 만들었습니다 … 초안에 없는 두 번째 조각입니다"'
    text, n = strip_unverbatim_quotes(quoted, DRAFT)
    assert n == 1 and '"' not in text


def test_protected_terms_are_full_phrases_without_parentheses() -> None:
    assert protected_terms("삼성전자", "반도체 공정 데이터 분석 (신입)") == [
        "삼성전자",
        "반도체 공정 데이터 분석",
    ]
    assert protected_terms("가상전자", "") == ["가상전자"]
    assert protected_terms("가상전자", "가상전자") == ["가상전자"]  # 중복 제거


def test_lost_terms_compares_whole_phrases_only() -> None:
    terms = ["삼성전자", "반도체 공정 데이터 분석"]
    original = "삼성전자 반도체 공정 데이터 분석 직무에서도 로그를 정리했습니다."
    assert lost_terms(original, "공정 로그를 정리했습니다.", terms) == terms
    assert (
        lost_terms(original, "삼성전자의 반도체공정데이터분석 직무에서 일하고 싶습니다.", terms)
        == []
    )
    # 단어 단위(데이터)는 비교하지 않는다: 직무명 전체가 원문에 없으면 문제 삼지 않는다
    assert lost_terms("데이터를 정리했습니다.", "정리했습니다.", terms) == []
    assert squash(" 가 나 ") == "가나"
