"""사업보고서 RAG 스키마: 보고서 참조, 섹션 트리, 청크, 검색 결과."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from jobbrief.schemas.citation import Citation

PATH_SEP = " > "
SNIPPET_MAX = 200


class ReportRef(BaseModel):
    """공시검색에서 찾은 사업보고서 한 건."""

    corp_code: str
    corp_name: str
    rcept_no: str
    rcept_dt: str  # YYYYMMDD
    report_nm: str
    bsns_year: int

    @property
    def is_correction(self) -> bool:
        """`[기재정정]` 정정 보고서인지."""
        return self.report_nm.startswith("[기재정정]")


class Block(BaseModel):
    """섹션 본문의 한 단위(문단 또는 표). `subheading`은 그 위치에서 가장 가까운 굵은 소제목."""

    kind: Literal["text", "table"]
    text: str
    subheading: str | None = None


class Section(BaseModel):
    """섹션 트리의 한 노드(자기 본문만). 예: path=["II. 사업의 내용", "1. 사업의 개요"]."""

    path: list[str]
    title: str
    blocks: list[Block] = Field(default_factory=list)

    @property
    def path_str(self) -> str:
        """경로를 ' > '로 이은 문자열."""
        return PATH_SEP.join(self.path)

    @property
    def text(self) -> str:
        """문단 텍스트(표 제외)."""
        return "\n".join(b.text for b in self.blocks if b.kind == "text")

    @property
    def tables(self) -> list[str]:
        """평탄화된 표 텍스트 목록."""
        return [b.text for b in self.blocks if b.kind == "table"]

    @property
    def n_chars(self) -> int:
        """본문 전체 글자 수."""
        return sum(len(b.text) for b in self.blocks)


class Chunk(BaseModel):
    """색인 단위. `embed_text`(헤더+본문)를 임베딩하고 본문만 저장·표시한다."""

    chunk_id: str  # f"{rcept_no}:{섹션 인덱스}:{청크 인덱스}"
    rcept_no: str
    section_index: int
    chunk_index: int
    section_path: list[str]
    subheading: str | None = None
    text: str
    header: str

    @property
    def embed_text(self) -> str:
        """임베딩 입력: `[회사 | 연도 | 경로]` 헤더 + 본문."""
        return f"{self.header}\n{self.text}"


class RetrievedChunk(BaseModel):
    """검색 결과 청크."""

    chunk_id: str
    text: str
    corp_code: str
    corp_name: str
    rcept_no: str
    rcept_dt: str
    bsns_year: int
    section_path: str
    subheading: str | None = None
    score: float  # 코사인 유사도(클수록 유사)

    @property
    def location(self) -> str:
        """섹션 경로(+소제목) 표기."""
        return f"{self.section_path}{PATH_SEP + self.subheading if self.subheading else ''}"

    def to_citation(self) -> Citation:
        """인용 객체로 변환한다."""
        d = self.rcept_dt
        date = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else (d or None)
        return Citation(
            source_type="business_report",
            title=self.location,
            ref=self.chunk_id,
            date=date,
            snippet=self.text[:SNIPPET_MAX],
        )
