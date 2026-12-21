"""이력서 → 경험 DB: 로드, 추출, id가 안정적인 저장소."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from jobbrief.llm.client import LLMClient
from jobbrief.llm.prompt_loader import load_prompt
from jobbrief.schemas.experience import Experience, ExtractedExperience

logger = logging.getLogger(__name__)

EXPERIENCE_MAX_TOKENS = 8192
TITLE_MATCH_THRESHOLD = 85.0
TEXT_SUFFIXES = {".txt", ".md"}
_WS_RE = re.compile(r"\s+")
_ID_RE = re.compile(r"^exp-(\d+)$")


class _ExperienceResponse(BaseModel):
    experiences: list[ExtractedExperience]


# ── 이력서 로드 ──────────────────────────────────────────
def load_resume(path: Path | str) -> str:
    """.txt/.md/.pdf 이력서를 텍스트로 읽는다. 텍스트가 없으면 ValueError."""
    file = Path(path)
    if not file.is_file():
        raise FileNotFoundError(f"이력서 파일이 없습니다: {file}")
    suffix = file.suffix.lower()
    if suffix in TEXT_SUFFIXES:
        text = file.read_text(encoding="utf-8-sig")
    elif suffix == ".pdf":
        from pypdf import PdfReader

        text = "\n".join((page.extract_text() or "") for page in PdfReader(str(file)).pages)
    else:
        raise ValueError(f"지원하지 않는 이력서 형식입니다: {suffix} (.txt/.md/.pdf)")
    if not text.strip():
        raise ValueError(f"이력서에서 텍스트를 읽지 못했습니다(스캔 PDF일 수 있음): {file.name}")
    return text


def find_resume(user_dir: Path) -> Path | None:
    """`user_dir/resume.*` 중 지원 형식 파일 하나(없으면 None)."""
    for suffix in (".pdf", ".md", ".txt"):
        candidate = user_dir / f"resume{suffix}"
        if candidate.is_file():
            return candidate
    return None


# ── 추출 ──────────────────────────────────────────
def _compact(text: str) -> str:
    return _WS_RE.sub("", text)


def find_unsupported_excerpts(resume_text: str, items: list[ExtractedExperience]) -> list[str]:
    """`source_excerpt`가 이력서 원문에 없는(또는 비어 있는) 경험 제목들."""
    haystack = _compact(resume_text)
    return [
        item.title
        for item in items
        if not item.source_excerpt or _compact(item.source_excerpt) not in haystack
    ]


def extract_experiences(resume_text: str, *, llm: LLMClient) -> list[ExtractedExperience]:
    """이력서에서 경험을 추출한다(LLM 1회). id는 `ExperienceStore.merge`가 부여한다."""
    if not resume_text.strip():
        raise ValueError("이력서 텍스트가 비어 있습니다")
    prompt = load_prompt("analysis/experience_extractor.md", resume_text=resume_text)
    parsed = llm.complete_json(
        prompt.system, prompt.user, _ExperienceResponse, max_tokens=EXPERIENCE_MAX_TOKENS
    )
    for title in find_unsupported_excerpts(resume_text, parsed.experiences):
        logger.warning("원문 근거(source_excerpt)를 확인할 수 없는 경험: %s", title)
    return parsed.experiences


# ── 저장소 ──────────────────────────────────────────
class _StoreFile(BaseModel):
    next_id: int = 1
    experiences: list[Experience] = Field(default_factory=list)


def _title_key(title: str) -> str:
    return _compact(title).lower()


class ExperienceStore:
    """`experiences.json` 읽기/쓰기. 한 번 쓴 id는 재사용하지 않는다(`next_id`로 보장)."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def _read(self) -> _StoreFile:
        if not self.path.exists():
            return _StoreFile()
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        data = (
            _StoreFile(experiences=raw) if isinstance(raw, list) else _StoreFile.model_validate(raw)
        )
        used = [int(m.group(1)) for e in data.experiences if (m := _ID_RE.match(e.id))]
        data.next_id = max(data.next_id, max(used, default=0) + 1)  # 손으로 추가한 id도 보호
        return data

    def load(self) -> list[Experience]:
        """저장된 경험 목록."""
        return self._read().experiences

    def _write(self, data: _StoreFile) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(data.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def save(self, items: list[Experience]) -> list[Experience]:
        """사용자가 편집한 목록으로 저장소를 통째로 교체한다.

        `id`가 빈 항목(새로 추가한 행)에는 새 id를 부여하고, 삭제된 id는 재사용하지 않는다.
        """
        data = self._read()
        result: list[Experience] = []
        for item in items:
            if item.id:
                result.append(item)
                continue
            result.append(item.model_copy(update={"id": f"exp-{data.next_id:02d}"}))
            data.next_id += 1
        data.experiences = result
        self._write(data)
        return result

    def merge(
        self, extracted: list[ExtractedExperience], *, overwrite: bool = False
    ) -> list[Experience]:
        """새로 추출한 경험을 저장소에 반영한다.

        제목 유사도 ≥ 85인 기존 경험은 같은 것으로 보고 id를 유지한다.
        - 기본(병합): 매칭된 기존 항목은 그대로 두어 손으로 고친 내용을 보존하고,
          새 경험만 새 id로 추가.
        - overwrite: 매칭된 항목은 id만 유지하고 내용을 교체하며, 매칭되지 않은 기존 항목은 삭제.
        기존 id는 삭제되더라도 재사용하지 않는다.
        """
        data = self._read()
        existing = {e.id: e for e in data.experiences}
        matched: dict[str, ExtractedExperience] = {}
        new_items: list[ExtractedExperience] = []
        for item in extracted:
            best_id, best_score = None, 0.0
            for exp_id, old in existing.items():
                if exp_id in matched:
                    continue
                score = fuzz.ratio(_title_key(item.title), _title_key(old.title))
                if score > best_score:
                    best_id, best_score = exp_id, score
            if best_id is not None and best_score >= TITLE_MATCH_THRESHOLD:
                matched[best_id] = item
            else:
                new_items.append(item)

        result: list[Experience] = []
        for exp_id, old in existing.items():
            if exp_id in matched:
                result.append(
                    Experience(id=exp_id, **matched[exp_id].model_dump()) if overwrite else old
                )
            elif not overwrite:
                result.append(old)
            else:
                logger.info("재추출에서 사라진 경험을 삭제합니다: %s %s", exp_id, old.title)
        for item in new_items:
            result.append(Experience(id=f"exp-{data.next_id:02d}", **item.model_dump()))
            data.next_id += 1
        data.experiences = result
        self._write(data)
        logger.info("경험 DB: 유지 %d, 신규 %d, 전체 %d", len(matched), len(new_items), len(result))
        return result
