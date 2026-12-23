"""UI 공용 상태·저장소: 무거운 객체 캐시, 현재 브리프, 브리프별 서류·면접 결과 파일.

저장 파일 이름은 CLI(`scripts/documents.py`, `scripts/interview.py`)와 같아서 서로 불러올 수 있다.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from hashlib import sha1
from pathlib import Path
from typing import Any

import streamlit as st

from jobbrief.analysis.experience import ExperienceStore
from jobbrief.analysis.news_policy import strip_news, strip_news_questions
from jobbrief.config import get_settings
from jobbrief.documents.render import render_documents, render_review
from jobbrief.graph.deps import BriefDeps, default_deps
from jobbrief.graph.experience_names import experience_titles
from jobbrief.interview.mock_store import latest_record, save_record
from jobbrief.interview.render import render_answer_review, render_questions
from jobbrief.llm.client import AnthropicClient, LLMClient, make_brief_client
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.documents import DocumentsResult, EssayReview
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import (
    AnswerReview,
    InterviewQuestion,
    InterviewResult,
    MockRecord,
)
from jobbrief.schemas.posting import EssayQuestion
from jobbrief.ui.demo import is_demo

logger = logging.getLogger(__name__)


class DemoReadOnlyError(RuntimeError):
    """데모 모드에서 외부 호출이나 저장을 하려 할 때."""


def _forbid_in_demo(what: str) -> None:
    """데모 모드면 `what`을 막는다. 화면이 이미 막아 두지만 코드에서도 한 번 더 막는다."""
    if is_demo():
        raise DemoReadOnlyError(f"데모에서는 {what}을(를) 할 수 없습니다.")


# ── 캐시된 무거운 객체 ──
@st.cache_resource
def get_llm() -> LLMClient:
    """LLM 클라이언트(키가 없으면 예외). 데모 모드에서는 만들지 않는다."""
    _forbid_in_demo("LLM 호출")
    return AnthropicClient()


@st.cache_resource
def get_base_deps() -> BriefDeps:
    """DART·검색기(임베딩 모델)를 포함한 실제 의존성. 임베딩 모델은 백그라운드로 미리 로드.

    브리프 그래프만 `LLM_EFFORT_BRIEF` 설정을 따른다(서류·면접은 `get_llm()`, 항상 기본값).
    데모 모드에서는 만들지 않는다.
    """
    _forbid_in_demo("브리프 분석")
    deps = default_deps(make_brief_client(), ingest=True)
    retriever = deps.retriever
    if retriever is not None:

        def warm_up() -> None:
            try:
                retriever.embedder.embed_query("워밍업")
            except Exception:
                logger.exception("임베딩 모델 사전 로드 실패(무시)")

        threading.Thread(target=warm_up, name="embedder-warmup", daemon=True).start()
    return deps


def api_status() -> dict[str, bool]:
    """API 키 설정 여부(값은 노출하지 않는다)."""
    s = get_settings()
    return {
        # 빈 값(`KEY=`)은 없는 것으로 본다
        "Anthropic": bool(s.anthropic_api_key),
        "DART": bool(s.dart_api_key),
        "네이버 검색(뉴스 탭)": bool(s.naver_client_id and s.naver_client_secret),
    }


def user_dir() -> Path:
    """사용자 데이터 디렉터리(`data/user`). 데모 모드에서는 저장된 예시(`data/demo`)."""
    s = get_settings()
    return s.demo_data_dir if s.demo_mode else s.user_dir


def experience_store() -> ExperienceStore:
    """경험 DB."""
    return ExperienceStore(user_dir() / "experiences.json")


def experience_names() -> dict[str, str]:
    """경험 ID → 제목. 화면에 그릴 때 ID 대신 쓴다."""
    return experience_titles(experience_store().load())


# ── 브리프 ──
def _demo_created_at(path: Path) -> str:
    """데모 브리프 정렬 키(생성 시각). 체크아웃마다 달라지는 파일 수정 시각은 쓰지 않는다."""
    try:
        return str(JobBrief.model_validate_json(path.read_text(encoding="utf-8-sig")).created_at)
    except Exception:
        logger.exception("데모 브리프 읽기 실패: %s", path.name)
        return ""


def list_briefs() -> list[str]:
    """저장된 브리프 ID, 최근 것부터. 데모 모드에서는 생성 시각 기준이다."""
    files = list((user_dir() / "briefs").glob("*.json"))
    key = _demo_created_at if is_demo() else (lambda p: p.stat().st_mtime)
    return [p.stem for p in sorted(files, key=key, reverse=True)]


def ensure_demo_brief() -> None:
    """데모 모드에서 현재 브리프가 없으면 첫 예시를 불러온다(들어오자마자 내용이 보이게)."""
    if not is_demo() or current_brief() is not None:
        return
    for brief_id in list_briefs():
        try:
            set_brief(read_brief(brief_id))
        except Exception:
            logger.exception("데모 브리프 불러오기 실패: %s", brief_id)
        else:
            return


def read_brief(brief_id: str) -> JobBrief:
    """저장된 브리프를 읽는다. 뉴스가 꺼져 있으면 뉴스 파생분은 뺀다."""
    path = user_dir() / "briefs" / f"{brief_id}.json"
    return strip_news(JobBrief.model_validate_json(path.read_text(encoding="utf-8-sig")))


@st.cache_data(show_spinner=False)
def _label_for(brief_id: str, mtime: float) -> str:
    """파일 수정 시각이 같으면 캐시를 쓰는 '회사 · 직무 · 날짜' 라벨."""
    try:
        brief = read_brief(brief_id)
    except Exception:
        logger.exception("브리프 라벨 읽기 실패: %s", brief_id)
        return brief_id
    p = brief.posting
    return f"{p.company_name} · {p.job_title} · {brief.created_at:%Y-%m-%d}"


def brief_label(brief_id: str) -> str:
    """저장된 브리프의 읽기 쉬운 이름. 읽을 수 없으면 ID를 그대로 쓴다."""
    path = user_dir() / "briefs" / f"{brief_id}.json"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return brief_id
    return _label_for(brief_id, mtime)


def current_brief() -> JobBrief | None:
    """분석 탭에서 만들었거나 불러온 현재 브리프."""
    return st.session_state.get("brief")


def set_brief(brief: JobBrief, *, keep_run: bool = False) -> None:
    """현재 브리프를 바꾼다. 다른 브리프를 불러오면 진행 중이던 실행 기록은 버린다."""
    st.session_state["brief"] = brief
    if not keep_run:
        st.session_state["run"] = None


def brief_title(brief: JobBrief) -> str:
    """'회사 / 직무' 표시 문자열."""
    return f"{brief.posting.company_name} / {brief.posting.job_title}"


# ── 서류 ──
def _docs_dir(*, create: bool = False) -> Path:
    """서류 결과 폴더. 읽을 때는 만들지 않는다(데모 폴더가 읽기만으로 바뀌면 안 된다)."""
    path = user_dir() / "documents"
    if create:
        _forbid_in_demo("저장")
        path.mkdir(parents=True, exist_ok=True)
    return path


def load_documents(brief_id: str) -> DocumentsResult | None:
    """저장된 서류 준비 결과(없으면 None)."""
    path = _docs_dir() / f"{brief_id}.documents.json"
    if not path.is_file():
        return None
    return DocumentsResult.model_validate_json(path.read_text(encoding="utf-8"))


def save_documents(
    result: DocumentsResult,
    questions: list[EssayQuestion],
    experiences: list[Experience],
    brief: JobBrief,
) -> None:
    """서류 준비 결과를 JSON과 마크다운으로 저장한다."""
    out = _docs_dir(create=True)
    (out / f"{result.brief_id}.documents.json").write_text(
        result.model_dump_json(indent=2), "utf-8"
    )
    (out / f"{result.brief_id}.md").write_text(
        render_documents(result, questions, experiences, brief), "utf-8"
    )


def load_essay_review(brief_id: str, question_id: str) -> EssayReview | None:
    """문항의 가장 최근 첨삭 결과(없으면 None)."""
    path = _docs_dir() / f"{brief_id}.review-{question_id}.json"
    if not path.is_file():
        return None
    return EssayReview.model_validate_json(path.read_text(encoding="utf-8"))


def save_essay_review(brief_id: str, review: EssayReview, question: EssayQuestion) -> None:
    """첨삭 결과를 JSON(재표시용)과 마크다운으로 저장한다."""
    out = _docs_dir(create=True)
    (out / f"{brief_id}.review-{question.id}.json").write_text(
        review.model_dump_json(indent=2), "utf-8"
    )
    (out / f"{brief_id}.review-{question.id}.md").write_text(
        render_review(review, question), "utf-8"
    )


# ── 면접 ──
def _interview_dir(*, create: bool = False) -> Path:
    """면접 결과 폴더. 읽을 때는 만들지 않는다."""
    path = user_dir() / "interview"
    if create:
        _forbid_in_demo("저장")
        path.mkdir(parents=True, exist_ok=True)
    return path


def load_interview(brief_id: str) -> InterviewResult | None:
    """저장된 예상 질문(없으면 None)."""
    path = _interview_dir() / f"{brief_id}.interview.json"
    if not path.is_file():
        return None
    result = InterviewResult.model_validate_json(path.read_text(encoding="utf-8"))
    result = strip_news_questions(result)
    if not result.set_id:
        result = result.model_copy(update={"set_id": _legacy_set_id(result)})
    return result


def _legacy_set_id(result: InterviewResult) -> str:
    """세트 ID가 생기기 전에 저장한 질문 세트의 ID. 질문이 같으면 늘 같다."""
    text = "\n".join(f"{q.id} {q.question}" for q in result.questions)
    return "legacy-" + sha1(text.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]


def save_interview(result: InterviewResult, experiences: list[Experience]) -> None:
    """예상 질문을 JSON과 마크다운으로 저장한다."""
    out = _interview_dir(create=True)
    (out / f"{result.brief_id}.interview.json").write_text(
        result.model_dump_json(indent=2), "utf-8"
    )
    (out / f"{result.brief_id}.questions.md").write_text(
        render_questions(result, experiences), "utf-8"
    )


def load_mock_record(brief_id: str) -> MockRecord | None:
    """저장된 가장 최근 모의 면접 기록(없으면 None). 데모에서는 저장된 예시 기록이다."""
    return latest_record(_interview_dir(), brief_id)


def save_mock_record(record: MockRecord) -> None:
    """모의 면접 기록을 저장한다(데모에서는 막는다)."""
    save_record(_interview_dir(create=True), record)


def _answer_path(brief_id: str, question_id: str, set_id: str) -> Path:
    """세트마다 파일이 달라 새 세트의 피드백이 옛 파일을 덮어쓰지 않는다."""
    return _interview_dir() / f"{brief_id}.answer-{question_id}.{set_id}.json"


def load_answer_review(brief_id: str, question_id: str, set_id: str) -> AnswerReview | None:
    """현재 질문 세트에서 받은 가장 최근 답변 피드백(없으면 None).

    화면 표시와 연습 현황 집계는 모두 이 함수를 거쳐 옛 세트의 피드백을 빼야 한다.
    """
    path = _answer_path(brief_id, question_id, set_id)
    if not path.is_file():
        return None
    review = AnswerReview.model_validate_json(path.read_text(encoding="utf-8"))
    return review if review.set_id == set_id else None


def save_answer_review(
    brief_id: str, review: AnswerReview, question: InterviewQuestion, set_id: str
) -> None:
    """답변 피드백을 JSON(세트·질문별 최신 1건)과 시각이 붙은 마크다운(이력)으로 저장한다."""
    out = _interview_dir(create=True)
    review = review.model_copy(update={"set_id": set_id})
    _answer_path(brief_id, question.id, set_id).write_text(
        review.model_dump_json(indent=2), "utf-8"
    )
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    (out / f"{brief_id}.answer-{question.id}-{stamp}.md").write_text(
        render_answer_review(review, question, experience_store().load()), "utf-8"
    )


def session(key: str, default: Any) -> Any:
    """`st.session_state`에서 값을 읽고, 없으면 기본값을 넣어 돌려준다."""
    return st.session_state.setdefault(key, default)
