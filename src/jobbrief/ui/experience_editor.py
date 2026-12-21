"""'내 경험' 탭: 이력서 업로드 → 추출 → 표로 확인·수정·저장."""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import get_args

import pandas as pd
import streamlit as st

from jobbrief.analysis.experience import ExperienceStore, extract_experiences, load_resume
from jobbrief.schemas.experience import Experience, ExperienceType
from jobbrief.ui.demo import demo_notice, is_demo
from jobbrief.ui.notice import notice
from jobbrief.ui.state import experience_store, get_llm

logger = logging.getLogger(__name__)
COLUMNS = ["id", "title", "type", "period", "role", "situation", "actions", "results", "skills"]


def experiences_to_frame(items: list[Experience]) -> pd.DataFrame:
    """경험 목록을 편집용 표로. 리스트 필드는 줄바꿈(행동·결과)·쉼표(기술)로 합친다."""
    rows = [
        {
            "id": e.id,
            "title": e.title,
            "type": e.type,
            "period": e.period or "",
            "role": e.role or "",
            "situation": e.situation or "",
            "actions": "\n".join(e.actions),
            "results": "\n".join(e.results),
            "skills": ", ".join(e.skills),
        }
        for e in items
    ]
    return pd.DataFrame(rows, columns=COLUMNS)


def _lines(text: object) -> list[str]:
    return [line.strip() for line in str(text or "").splitlines() if line.strip()]


def frame_to_experiences(frame: pd.DataFrame, originals: list[Experience]) -> list[Experience]:
    """편집한 표를 경험 목록으로. 제목이 빈 행은 버리고 `source_excerpt`는 id로 보존한다."""
    excerpt = {e.id: e.source_excerpt for e in originals}
    valid_types = set(get_args(ExperienceType))
    out: list[Experience] = []
    for row in frame.to_dict("records"):
        title = str(row.get("title") or "").strip()
        if not title:
            continue
        exp_id = str(row.get("id") or "").strip()
        kind = row.get("type") if row.get("type") in valid_types else "other"
        out.append(
            Experience(
                id=exp_id,
                title=title,
                type=kind,
                period=str(row.get("period") or "").strip() or None,
                role=str(row.get("role") or "").strip() or None,
                situation=str(row.get("situation") or "").strip() or None,
                actions=_lines(row.get("actions")),
                results=_lines(row.get("results")),
                skills=[s.strip() for s in str(row.get("skills") or "").split(",") if s.strip()],
                source_excerpt=excerpt.get(exp_id),
            )
        )
    return out


def _extract_into_draft(uploaded, store: ExperienceStore) -> list[Experience]:
    """업로드한 이력서를 추출해, 저장하지 않고 기존 경험과 병합한 초안을 돌려준다.

    병합은 임시 폴더의 복사본에서만 하고 업로드 원본은 저장하지 않는다(개인정보).
    """
    with tempfile.TemporaryDirectory() as tmp:
        resume = Path(tmp) / f"resume{Path(uploaded.name).suffix.lower()}"
        resume.write_bytes(uploaded.getvalue())
        extracted = extract_experiences(load_resume(resume), llm=get_llm())
        scratch = ExperienceStore(Path(tmp) / "experiences.json")
        scratch.save(store.load())
        return scratch.merge(extracted)


def render_experience_editor() -> None:
    """경험 DB 편집 UI."""
    store = experience_store()
    st.subheader("내 경험 DB")
    if is_demo():  # 업로드·추출·수정·저장은 없고, 소재 추천이 참조한 가상 경험을 읽기만 한다
        demo_notice()
        st.dataframe(experiences_to_frame(store.load()), hide_index=True)
        return
    uploaded = st.file_uploader("이력서 업로드 (PDF/TXT/MD)", type=["pdf", "txt", "md"])
    if uploaded is not None and st.button("경험 추출하기"):
        try:
            with st.spinner("이력서에서 경험을 추출하는 중…"):
                st.session_state["exp_draft"] = _extract_into_draft(uploaded, store)
            notice("success", "추출했습니다. 아래 표에서 확인·수정한 뒤 [저장]을 누르세요.")
        except Exception:
            logger.exception("경험 추출 실패")
            notice("error", "이력서에서 경험을 추출하지 못했습니다. 파일을 확인해 주세요.")
    saved = store.load()
    draft = st.session_state.get("exp_draft")
    base = draft if draft is not None else saved
    if draft is not None:
        st.caption("주의 · 아직 저장되지 않은 초안입니다.")
    edited = st.data_editor(
        experiences_to_frame(base),
        key=f"exp_editor_{len(base)}_{draft is not None}",
        num_rows="dynamic",
        hide_index=True,
        column_config={
            "id": st.column_config.TextColumn("id", disabled=True, width="small"),
            "type": st.column_config.SelectboxColumn(
                "type", options=list(get_args(ExperienceType))
            ),
            "title": st.column_config.TextColumn("title", width="medium"),
            "role": st.column_config.TextColumn("role", width="medium"),
            "situation": st.column_config.TextColumn("situation", width="large"),
            "actions": st.column_config.TextColumn("actions (줄바꿈)", width="large"),
            "results": st.column_config.TextColumn("results (줄바꿈)", width="large"),
            "skills": st.column_config.TextColumn("skills (쉼표)"),
        },
    )
    if st.button("저장", type="primary"):
        items = frame_to_experiences(edited, saved)
        store.save(items)
        st.session_state.pop("exp_draft", None)
        notice("success", f"경험 {len(items)}개를 저장했습니다.")
