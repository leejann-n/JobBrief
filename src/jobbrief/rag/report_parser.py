"""사업보고서 XML → 섹션 트리.

## 실제 파일(삼성전자·이마트·신한지주 2025.12 사업보고서)에서 확인한 구조

- 루트 `DOCUMENT` 아래 `DOCUMENT-NAME`, `COMPANY-NAME`, `SUMMARY`, `BODY`. 본문은 `BODY`.
- `BODY > COVER`(표지)는 섹션이 아니므로 무시한다.
- 계층: `SECTION-1`(I~XII장) > `SECTION-2`(1., 2.…) > `SECTION-3`(7-1.…).
  제목은 각 섹션의 첫 직계 자식 `<TITLE>`.
- `LIBRARY`는 의미 없는 래퍼다. II장·III장의 `SECTION-2`들이 `LIBRARY`에 감싸여 있고,
  어떤 `LIBRARY`는 섹션 없이 본문(`P`, `TABLE-GROUP`)만 담는다 → 투명하게 통과한다.
- 본문은 `P`(문단)와 `TABLE-GROUP > TABLE`(표). 그 밖에 `PGBRK`(쪽나눔, 무시).
- 소제목("가. 시장위험" 등)은 별도 태그가 아니라 굵은 글씨 표시가 붙은 `P`다.
  굵기는 `USERMARK` 속성의 토큰("F-14 B", "B", "BU")으로 표시된다. 두 형태가 있다:
  `<P USERMARK="B">(환위험)</P>`(문단 전체가 굵음),
  `<P><SPAN USERMARK="F-14 B">가. 제목</SPAN>본문…</P>`(맨 앞 SPAN만 굵음).
- 표: `TABLE > COLGROUP + THEAD/TBODY > TR > TH/TD/TE/TU`. `ROWSPAN/COLSPAN` 사용.
  "(단위: 백만원)" 같은 셀 1~2개짜리 레이아웃 표가 많다.
- XML이 깨져 있다: 이스케이프 안 된 `&`(예: `R&D`)와 `<제 목>` 같은 꺾쇠 텍스트가 있어
  `xml.etree`는 3개 파일 모두 실패한다 → 관대한 `html.parser`로 트리를 직접 만든다.
- 분량: 재무제표 주석(24~59만 자, 표 수백~천 개), XII. 상세표(수만~17만 자)가 크다.
  이들은 기본 제외하고 트리 구성 단계에서 아예 버려 메모리를 아낀다.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

from jobbrief.schemas.report import Block, Section

MAX_TABLE_ROWS = 50
LAYOUT_TABLE_MAX_CELLS = 3
LAYOUT_TABLE_MAX_CHARS = 120
HEADING_MAX_CHARS = 60  # 굵은 문단 전체를 소제목으로 볼 최대 길이
LEAD_HEADING_MAX_CHARS = 60  # 문단 맨 앞 굵은 SPAN을 소제목으로 볼 최대 길이

_SECTION_RE = re.compile(r"^section-(\d)$")
_WS_RE = re.compile(r"[\s 　]+")
_BOLD_TOKEN_RE = re.compile(r"^B[A-Z]*$")
_UNIT_LINE_RE = re.compile(r"^[(（\[]?\s*단위")
_CELL_TAGS = {"td", "th", "te", "tu"}
_SEPARATED_TAGS = {"br", "p", "tr", "td", "th", "te", "tu", "div", "li"}
_KEEP_SPACE_PARENTS = {"p", "span", "td", "th", "te", "tu", "title", "a"}
_SKIP_TAGS = {"pgbrk", "colgroup", "col", "img", "image", "img-caption"}

# 제외 규칙 ────────────────────────────────────────
_BRACKET_TITLE_RE = re.compile(r"^【.*】$")  # 【 대표이사 등의 확인 】, 【 전문가의 확인 】
_TOC_TITLE_RE = re.compile(r"^(목\s*차|첨부\s*서류|참고\s*서류)")
_DETAIL_TOP_RE = re.compile(r"^XII\.\s*상세표")
_FS_TITLE_RE = re.compile(r"^\d+\.\s*(연결\s*)?재무제표(\s*주석)?$")
_NOTES_TITLE_RE = re.compile(r"주석$")


_CHAPTER_RE = re.compile(r"^([IVX]+)\.")
_VALID_CHAPTERS = frozenset(
    {"I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"}
)
DEFAULT_CHAPTERS = frozenset(
    {"II", "IV", "XI"}
)  # 사업의 내용 / 경영진단 / 그 밖의 투자자 보호 사항
REQUIRED_CHAPTER = "II"  # 보고서 검증(핵심 섹션 확인)에 필요해 항상 포함한다


def parse_chapters(spec: str) -> frozenset[str] | None:
    """'II,IV,XI' 같은 장 목록을 집합으로. 'all'이면 None(전체). II는 항상 포함한다."""
    text = spec.strip()
    if text.lower() == "all":
        return None
    names = {p.strip().upper() for p in text.split(",") if p.strip()}
    unknown = names - _VALID_CHAPTERS
    if unknown:
        raise ValueError(f"알 수 없는 장 번호: {sorted(unknown)} (I~XII 또는 all)")
    return frozenset(names | {REQUIRED_CHAPTER})


def is_excluded(
    level: int,
    title: str,
    *,
    include_financial_detail: bool = False,
    chapters: frozenset[str] | None = None,
) -> bool:
    """제목만으로 색인에서 뺄 섹션인지 판단한다(하위 섹션도 함께 제외된다).

    - 항상: `【…】` 확인서, 목차·첨부서류 목록
    - chapters가 주어지면: 그 밖의 장(최상위 섹션)
    - 기본(include_financial_detail=False): 재무제표 본문·주석, XII. 상세표
    """
    if level == 1 and _BRACKET_TITLE_RE.match(title):
        return True
    if _TOC_TITLE_RE.match(title):
        return True
    if level == 1 and chapters is not None:
        match = _CHAPTER_RE.match(title)
        if match is None or match.group(1) not in chapters:
            return True
    if include_financial_detail:
        return False
    if level == 1 and _DETAIL_TOP_RE.match(title):
        return True
    return bool(_FS_TITLE_RE.match(title) or _NOTES_TITLE_RE.search(title))


# ── 트리 구성 ────────────────────────────────────────
class _Node:
    __slots__ = ("tag", "usermark", "parent", "kids", "title", "skip")

    def __init__(self, tag: str, usermark: str, parent: _Node | None) -> None:
        self.tag = tag
        self.usermark = usermark
        self.parent = parent
        self.kids: list[_Node | str] = []
        self.title: str | None = None
        self.skip = parent.skip if parent is not None else False


def _norm(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def _flatten(node: _Node) -> str:
    """노드 아래 텍스트를 순서대로 이어 붙인다(블록 태그 사이는 공백)."""
    parts: list[str] = []
    for kid in node.kids:
        if isinstance(kid, str):
            parts.append(kid)
        elif kid.tag in _SEPARATED_TAGS:
            parts.append(f" {_flatten(kid)} ")
        else:
            parts.append(_flatten(kid))
    return "".join(parts)


class _TreeBuilder(HTMLParser):
    """깨진 XML도 받아들이는 트리 빌더. 제외 대상 섹션은 제목을 읽는 즉시 가지를 버린다."""

    def __init__(self, include_financial_detail: bool, chapters: frozenset[str] | None) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", "", None)
        self._cur = self.root
        self._detail = include_financial_detail
        self._chapters = chapters

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        usermark = next((v or "" for k, v in attrs if k == "usermark"), "")
        node = _Node(tag, usermark, self._cur)
        if not node.skip:
            self._cur.kids.append(node)
        self._cur = node

    def handle_endtag(self, tag: str) -> None:
        node: _Node | None = self._cur
        while node is not None and node.tag != tag:
            node = node.parent
        if node is None or node.parent is None:
            return  # 짝 없는 닫는 태그는 무시
        if tag == "title":
            self._on_title_closed(node)
        self._cur = node.parent

    def handle_data(self, data: str) -> None:
        cur = self._cur
        if cur.skip:
            return
        if data.strip():
            cur.kids.append(data)
        elif cur.tag in _KEEP_SPACE_PARENTS:
            cur.kids.append(" ")

    def _on_title_closed(self, title_node: _Node) -> None:
        section = title_node.parent
        if section is None or section.title is not None:
            return
        match = _SECTION_RE.match(section.tag)
        if not match or title_node.skip:
            return
        section.title = _norm(_flatten(title_node))
        if is_excluded(
            int(match.group(1)),
            section.title,
            include_financial_detail=self._detail,
            chapters=self._chapters,
        ):
            section.skip = True
            section.kids = [title_node]  # 이미 쌓인 하위 노드 해제


# ── 블록 추출 ────────────────────────────────────────
def _is_bold(node: _Node) -> bool:
    return any(_BOLD_TOKEN_RE.match(tok) for tok in node.usermark.split())


def _heading_of(p: _Node, text: str) -> str | None:
    """문단이 굵은 소제목이면(또는 굵은 머리말로 시작하면) 그 소제목 텍스트."""
    if _UNIT_LINE_RE.match(text):
        return None
    if _is_bold(p) and len(text) <= HEADING_MAX_CHARS:
        return text
    first = next((k for k in p.kids if not (isinstance(k, str) and not k.strip())), None)
    if isinstance(first, _Node) and first.tag == "span" and _is_bold(first):
        lead = _norm(_flatten(first))
        if 1 < len(lead) <= LEAD_HEADING_MAX_CHARS and not _UNIT_LINE_RE.match(lead):
            return lead
    return None


def _top_level_tables(node: _Node) -> list[_Node]:
    """node 아래 표를 찾는다(표 안의 표는 셀 텍스트로 합친다)."""
    if node.tag == "table":
        return [node]
    found: list[_Node] = []
    for kid in node.kids:
        if isinstance(kid, _Node):
            found.extend(_top_level_tables(kid))
    return found


def _rows_of(table: _Node) -> list[list[str]]:
    rows: list[list[str]] = []

    def visit(node: _Node) -> None:
        for kid in node.kids:
            if not isinstance(kid, _Node):
                continue
            if kid.tag == "tr":
                cells = [
                    _norm(_flatten(c))
                    for c in kid.kids
                    if isinstance(c, _Node) and c.tag in _CELL_TAGS
                ]
                cells = [c for c in cells if c]
                if cells:
                    rows.append(cells)
            elif kid.tag != "table":
                visit(kid)

    visit(table)
    return rows


# 번호 체계 순위(작을수록 상위): 1. > 가. > 1) > 가) > (1) > (가) > ① > 번호 없는 굵은 제목
_HEADING_STYLES: list[tuple[re.Pattern[str], int]] = [
    (re.compile(r"^\d{1,2}\.(?!\d)"), 1),
    (re.compile(r"^[가-하](?:-\d+)?\."), 2),
    (re.compile(r"^\d{1,2}\)"), 3),
    (re.compile(r"^[가-하]\)"), 4),
    (re.compile(r"^\(\d{1,2}\)"), 5),
    (re.compile(r"^\([가-하]\)"), 6),
    (re.compile(r"^[①-⑳]"), 7),
]
_UNNUMBERED_RANK = 8  # "(환율변동위험)", "[DX 부문]" 같은 이름만 있는 소제목은 번호 소제목의 하위
_INLINE_HEADING_SPLIT_RE = re.compile(r"(?<=\s)(?=\(\d{1,2}\)|\([가-하]\)|[①-⑳])")
HEADING_SEP = " > "


def _heading_rank(heading: str) -> int:
    for pattern, rank in _HEADING_STYLES:
        if pattern.match(heading):
            return rank
    return _UNNUMBERED_RANK


class _BlockBuilder:
    def __init__(self) -> None:
        self.blocks: list[Block] = []
        self._stack: list[tuple[int, str]] = []  # (번호 순위, 소제목) — 섹션 안에서만 유지

    @property
    def _sub(self) -> str | None:
        return HEADING_SEP.join(h for _, h in self._stack) or None

    def _push_heading(self, heading: str) -> None:
        """소제목을 번호 체계 계층으로 쌓는다. 같거나 하위 순위는 걷어내고 올린다.

        한 줄에 두 단계가 붙은 제목("나. 주요 재무위험관리 (1) 시장위험")은 나눠서 쌓는다.
        """
        for part in _INLINE_HEADING_SPLIT_RE.split(heading):
            part = part.strip()
            if not part:
                continue
            rank = _heading_rank(part)
            while self._stack and self._stack[-1][0] >= rank:
                self._stack.pop()
            self._stack.append((rank, part))

    def add_text(self, text: str, *, heading: str | None = None) -> None:
        if heading:
            self._push_heading(heading)
        self.blocks.append(Block(kind="text", text=text, subheading=self._sub))

    def add_paragraph(self, node: _Node) -> None:
        text = _norm(_flatten(node))
        if not text:
            return
        heading = _heading_of(node, text)
        if heading and text != heading and text.startswith(heading):
            text = f"{heading} {text[len(heading) :].strip()}"  # 원문은 머리말과 본문이 붙어 있다
        self.add_text(text, heading=heading)

    def add_table(self, table: _Node) -> None:
        rows = _rows_of(table)
        if not rows:
            return
        n_cells = sum(len(r) for r in rows)
        n_chars = sum(len(c) for r in rows for c in r)
        if n_cells <= LAYOUT_TABLE_MAX_CELLS and n_chars <= LAYOUT_TABLE_MAX_CHARS:
            self.add_text(" ".join(c for r in rows for c in r))  # 단위 표기 등 레이아웃 표
            return
        lines = [" | ".join(r) for r in rows]
        if len(lines) > MAX_TABLE_ROWS:
            omitted = len(lines) - MAX_TABLE_ROWS
            lines = [*lines[:MAX_TABLE_ROWS], f"… (이하 {omitted}행 생략)"]
        self.blocks.append(Block(kind="table", text="\n".join(lines), subheading=self._sub))


def _collect(node: _Node, builder: _BlockBuilder, nested: list[_Node]) -> None:
    """섹션 직속 내용을 builder에 모으고 하위 섹션은 nested에 담는다(LIBRARY는 통과)."""
    for kid in node.kids:
        if isinstance(kid, str):
            text = _norm(kid)
            if text:
                builder.add_text(text)
            continue
        tag = kid.tag
        if _SECTION_RE.match(tag):
            nested.append(kid)
        elif tag == "library":
            _collect(kid, builder, nested)
        elif tag == "title" or tag in _SKIP_TAGS:
            continue
        elif tag == "p":
            builder.add_paragraph(kid)
        elif tag in ("table-group", "table"):
            for table in _top_level_tables(kid):
                builder.add_table(table)
        else:
            builder.add_paragraph(kid)


def _walk_section(section: _Node, path: list[str], out: list[Section]) -> None:
    """섹션 하나(자기 본문 → 하위 섹션 순)를 out에 추가한다."""
    if section.skip:
        return
    title = section.title or ""
    sub_path = [*path, title]
    builder = _BlockBuilder()
    nested: list[_Node] = []
    _collect(section, builder, nested)
    if builder.blocks:
        out.append(Section(path=sub_path, title=title, blocks=builder.blocks))
    for child in nested:
        _walk_section(child, sub_path, out)


def _walk(container: _Node, out: list[Section]) -> None:
    """섹션이 아닌 노드(DOCUMENT, BODY 등)를 내려가며 최상위 섹션을 찾는다."""
    for kid in container.kids:
        if not isinstance(kid, _Node):
            continue
        if _SECTION_RE.match(kid.tag):
            _walk_section(kid, [], out)
        else:
            _walk(kid, out)


def parse_report_xml(
    xml: str,
    *,
    include_financial_detail: bool = False,
    chapters: frozenset[str] | None = None,
) -> list[Section]:
    """사업보고서 XML 문자열을 섹션 목록(문서 순서)으로 파싱한다. 본문 없는 섹션은 뺀다.

    chapters: 포함할 장 번호 집합(예: {"II", "IV", "XI"}). None이면 모든 장.
    """
    builder = _TreeBuilder(include_financial_detail, chapters)
    builder.feed(xml)
    builder.close()
    sections: list[Section] = []
    _walk(builder.root, sections)
    return sections


def parse_report_file(
    path: Path,
    *,
    include_financial_detail: bool = False,
    chapters: frozenset[str] | None = None,
) -> list[Section]:
    """XML 파일(UTF-8)을 파싱한다."""
    return parse_report_xml(
        path.read_text(encoding="utf-8"),
        include_financial_detail=include_financial_detail,
        chapters=chapters,
    )


_CORE_TOP_RE = re.compile(r"사업의\s*내용")
CORE_MIN_CHARS = 200


def has_core_sections(sections: list[Section]) -> bool:
    """핵심 섹션(II. 사업의 내용)에 실제 본문이 있는지. 정정본 폴백 판단에 쓴다."""
    chars = sum(s.n_chars for s in sections if s.path and _CORE_TOP_RE.search(s.path[0]))
    return chars >= CORE_MIN_CHARS
