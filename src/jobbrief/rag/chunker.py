"""섹션 → 청크. 섹션 경계를 넘지 않고, 같은 섹션 안에서만 겹침을 둔다.

- 문단/표 단위로 목표 글자 수(`size`)까지 채우고, 넘치면 새 청크를 연다.
- 굵은 소제목이 바뀌는 지점은 현재 청크가 충분히 찼을 때(`size`의 40% 이상) 경계로 쓴다.
- 한 단위가 `size`보다 길면 줄·문장 경계에서 쪼갠다(그래도 길면 글자 수로 자른다).
- 같은 섹션의 연속 청크는 앞 청크 끝 `overlap`자를 다음 청크 앞에 붙인다(단어 경계에 맞춤).
- 각 청크의 임베딩 입력은 `[회사 | 연도 | 섹션 경로 > 소제목]` 헤더 + 본문이다.
"""

from __future__ import annotations

import re

from jobbrief.schemas.report import PATH_SEP, Chunk, ReportRef, Section

SOFT_BOUNDARY_RATIO = 0.4  # 소제목 경계로 끊을 최소 채움 비율
MIN_TAIL_CHARS = 150  # 섹션 마지막 조각이 이보다 짧으면 앞 청크에 합친다
TAIL_MERGE_SLACK = 1.25  # 합쳐도 size의 이 배수까지만
HEADER_SUBHEADING_MAX = 100
_CORP_SUFFIX_RE = re.compile(r"\(주\)|㈜|주식회사")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?。])\s+")


def clean_corp_name(name: str) -> str:
    """헤더용 회사명: '(주)'·'주식회사'를 떼고 공백을 정리한다."""
    return re.sub(r"\s+", " ", _CORP_SUFFIX_RE.sub("", name)).strip()


def _fit_subheading(subheading: str) -> str:
    """계층 소제목이 길면 상위 단계부터 떼어 낸다(가장 가까운 소제목은 유지)."""
    levels = subheading.split(PATH_SEP)
    dropped = False
    while len(levels) > 1 and len(PATH_SEP.join(levels)) > HEADER_SUBHEADING_MAX:
        levels.pop(0)
        dropped = True
    text = PATH_SEP.join(levels)
    if len(text) > HEADER_SUBHEADING_MAX:
        text = text[: HEADER_SUBHEADING_MAX - 1] + "…"
    return f"…{PATH_SEP}{text}" if dropped else text


def build_header(ref: ReportRef, path: list[str], subheading: str | None) -> str:
    """`[회사명 | 연도 | 섹션 경로 > 소제목]` 헤더."""
    location = PATH_SEP.join(path)
    if subheading:
        location = f"{location}{PATH_SEP}{_fit_subheading(subheading)}"
    return f"[{clean_corp_name(ref.corp_name)} | {ref.bsns_year} | {location}]"


def _hard_cut(text: str, size: int) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]


def split_long(text: str, size: int) -> list[str]:
    """`size`보다 긴 텍스트를 줄/문장 경계에서 `size` 이하 조각으로 나눈다."""
    if len(text) <= size:
        return [text]
    atoms: list[str] = []
    for line in text.split("\n"):
        for sentence in _SENTENCE_SPLIT_RE.split(line):
            atoms.extend(_hard_cut(sentence, size) if len(sentence) > size else [sentence])
    pieces: list[str] = []
    buf = ""
    for atom in atoms:
        if buf and len(buf) + 1 + len(atom) > size:
            pieces.append(buf)
            buf = atom
        else:
            buf = f"{buf} {atom}" if buf else atom
    if buf:
        pieces.append(buf)
    return pieces


def overlap_tail(text: str, overlap: int) -> str:
    """text 끝 `overlap`자 이내의 꼬리. 단어 중간에서 시작하면 다음 공백부터 쓴다."""
    if overlap <= 0 or not text:
        return ""
    if len(text) <= overlap:
        return text
    tail = text[-overlap:]
    if not text[-overlap - 1].isspace():
        cut = re.search(r"\s", tail)
        tail = tail[cut.end() :] if cut else tail
    return tail.strip()


class _SectionChunker:
    """섹션 하나를 청크 목록으로 만든다."""

    def __init__(self, size: int, overlap: int) -> None:
        self.size = size
        self.overlap = overlap
        self.pieces: list[tuple[str, str | None]] = []  # (본문, 시작 소제목)
        self._parts: list[str] = []
        self._prefix = ""
        self._len = 0
        self._fresh = 0
        self._start_sub: str | None = None
        self._last_sub: str | None = None
        self._after_soft_break = False  # 현재 버퍼가 소제목 경계 뒤에서 시작했는지

    def _reset(self, prefix: str) -> None:
        self._prefix = prefix
        self._parts = []
        self._len = len(prefix)
        self._fresh = 0

    def _text(self) -> str:
        return "\n".join([self._prefix, *self._parts] if self._prefix else self._parts)

    def _flush(self, *, carry_overlap: bool) -> None:
        text = self._text()
        self.pieces.append((text, self._start_sub))
        self._after_soft_break = not carry_overlap
        self._reset(overlap_tail(text, self.overlap) if carry_overlap else "")

    def add(self, text: str, subheading: str | None) -> None:
        """한 단위(문단/표 조각)를 추가한다."""
        if self._parts:
            changed = subheading != self._last_sub
            if changed and self._fresh >= self.size * SOFT_BOUNDARY_RATIO:
                self._flush(carry_overlap=False)
            elif self._len + 1 + len(text) > self.size:
                self._flush(carry_overlap=True)
        if not self._parts:
            self._start_sub = subheading
        self._parts.append(text)
        self._len += len(text) + (1 if self._len else 0)
        self._fresh += len(text)
        self._last_sub = subheading

    def finish(self) -> list[tuple[str, str | None]]:
        """남은 버퍼를 비운다. 크기 초과로 이어진 너무 짧은 꼬리는 앞 청크에 합친다.

        소제목 경계 뒤의 꼬리는 소제목 메타데이터를 지키려고 합치지 않는다.
        """
        if self._parts:
            if (
                self._fresh < MIN_TAIL_CHARS
                and not self._after_soft_break
                and self.pieces
                and len(self.pieces[-1][0]) + self._fresh < self.size * TAIL_MERGE_SLACK
            ):
                prev, sub = self.pieces[-1]
                self.pieces[-1] = (prev + "\n" + "\n".join(self._parts), sub)
            else:
                self._flush(carry_overlap=False)
        return self.pieces


def chunk_sections(
    sections: list[Section], ref: ReportRef, *, size: int = 900, overlap: int = 120
) -> list[Chunk]:
    """섹션 목록을 청크로 나눈다. chunk_id = `{rcept_no}:{섹션 인덱스}:{청크 인덱스}`."""
    chunks: list[Chunk] = []
    for section_index, section in enumerate(sections):
        sc = _SectionChunker(size, overlap)
        for block in section.blocks:
            for piece in split_long(block.text, size):
                sc.add(piece, block.subheading)
        for chunk_index, (text, sub) in enumerate(sc.finish()):
            chunks.append(
                Chunk(
                    chunk_id=f"{ref.rcept_no}:{section_index}:{chunk_index}",
                    rcept_no=ref.rcept_no,
                    section_index=section_index,
                    chunk_index=chunk_index,
                    section_path=section.path,
                    subheading=sub,
                    text=text,
                    header=build_header(ref, section.path, sub),
                )
            )
    return chunks
