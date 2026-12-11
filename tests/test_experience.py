"""경험 추출·저장소 테스트(FakeLLM)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from jobbrief.analysis.experience import (
    ExperienceStore,
    extract_experiences,
    find_resume,
    load_resume,
)
from jobbrief.llm.fake import FakeLLMClient
from jobbrief.schemas.experience import ExtractedExperience

RESUME = Path(__file__).parent / "fixtures" / "resume_sample.txt"


def _exp(title: str, **kw) -> dict:
    base = {
        "title": title,
        "type": "project",
        "period": None,
        "role": None,
        "situation": None,
        "actions": ["a"],
        "results": ["r"],
        "skills": ["Python"],
        "source_excerpt": None,
    }
    return {**base, **kw}


def _llm(*experiences: dict) -> FakeLLMClient:
    return FakeLLMClient([json.dumps({"experiences": list(experiences)}, ensure_ascii=False)])


# ── load_resume ──
def test_load_resume_txt() -> None:
    assert "공정 불량 예측 모델" in load_resume(RESUME)


def test_load_resume_errors(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_resume(tmp_path / "none.txt")
    (tmp_path / "r.docx").write_text("x")
    with pytest.raises(ValueError, match="지원하지 않는"):
        load_resume(tmp_path / "r.docx")
    (tmp_path / "empty.txt").write_text("  \n")
    with pytest.raises(ValueError, match="텍스트를 읽지 못했"):
        load_resume(tmp_path / "empty.txt")


def test_load_resume_pdf_text(tmp_path: Path) -> None:
    stream = b"BT /F1 12 Tf 72 720 Td (Hello Resume) Tj ET"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, xref)
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(out)
    assert "Hello Resume" in load_resume(pdf)


def test_find_resume(tmp_path: Path) -> None:
    assert find_resume(tmp_path) is None
    (tmp_path / "resume.md").write_text("x")
    assert find_resume(tmp_path) == tmp_path / "resume.md"


# ── extract ──
def test_extract_experiences_and_excerpt_check(caplog: pytest.LogCaptureFixture) -> None:
    text = RESUME.read_text(encoding="utf-8")
    llm = _llm(
        _exp("공정 불량 예측 모델 개발", source_excerpt="랜덤 포레스트로 불량 예측 모델을 구현해"),
        _exp("지어낸 경험", source_excerpt="이력서에 없는 문장입니다"),
    )
    with caplog.at_level(logging.WARNING):
        items = extract_experiences(text, llm=llm)
    assert [i.title for i in items] == ["공정 불량 예측 모델 개발", "지어낸 경험"]
    warned = [r.message for r in caplog.records if "source_excerpt" in r.message]
    assert len(warned) == 1 and "지어낸 경험" in warned[0]
    assert '"id"' not in llm.calls[0][1]  # v2 프롬프트는 id를 요구하지 않는다


def test_certificate_and_education_types_accepted() -> None:
    llm = _llm(
        _exp("정보처리기사", type="certificate", actions=[], results=[]),
        _exp("가상대학교 산업공학과 학사", type="education"),
    )
    items = extract_experiences("정보처리기사 가상대학교 산업공학과 학사", llm=llm)
    assert [i.type for i in items] == ["certificate", "education"]


# ── store ──
def _extracted(*titles: str) -> list[ExtractedExperience]:
    return [ExtractedExperience(title=t, results=[f"{t} 결과"]) for t in titles]


def test_store_assigns_sequential_ids(tmp_path: Path) -> None:
    store = ExperienceStore(tmp_path / "e.json")
    result = store.merge(_extracted("프로젝트 A", "인턴십 B"))
    assert [e.id for e in result] == ["exp-01", "exp-02"]
    assert [e.id for e in store.load()] == ["exp-01", "exp-02"]


def test_merge_keeps_ids_and_user_edits(tmp_path: Path) -> None:
    store = ExperienceStore(tmp_path / "e.json")
    store.merge(_extracted("공정 불량 예측 모델 개발", "가상물류 데이터팀 인턴"))
    data = json.loads(store.path.read_text(encoding="utf-8"))
    data["experiences"][0]["results"] = ["손으로 고친 결과"]
    store.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    result = store.merge(_extracted("공정 불량 예측 모델 개발 ", "새 동아리 활동"))
    by_id = {e.id: e for e in result}
    assert by_id["exp-01"].results == ["손으로 고친 결과"]  # 병합은 기존 내용 보존
    assert "exp-02" in by_id  # 이번 추출에 없어도 병합에서는 유지
    assert by_id["exp-03"].title == "새 동아리 활동"


def test_overwrite_replaces_content_and_never_reuses_ids(tmp_path: Path) -> None:
    store = ExperienceStore(tmp_path / "e.json")
    store.merge(_extracted("프로젝트 알파 개발", "인턴십 베타"))
    result = store.merge(_extracted("프로젝트 알파 개발"), overwrite=True)
    assert [e.id for e in result] == ["exp-01"]
    assert result[0].results == ["프로젝트 알파 개발 결과"]
    again = store.merge(_extracted("프로젝트 알파 개발", "전혀 다른 경험"), overwrite=True)
    assert [e.id for e in again] == ["exp-01", "exp-03"]  # exp-02는 재사용하지 않는다


def test_store_accepts_plain_list_file(tmp_path: Path) -> None:
    path = tmp_path / "e.json"
    path.write_text(
        json.dumps(
            [{"id": "exp-07", "title": "수기 입력", "actions": [], "results": [], "skills": []}]
        ),
        encoding="utf-8",
    )
    store = ExperienceStore(path)
    assert store.load()[0].id == "exp-07"
    assert store.merge(_extracted("다른 경험"))[-1].id == "exp-08"
