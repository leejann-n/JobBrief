"""사업보고서 파서: 섹션 경로, 표 평탄화, 소제목, 제외 규칙."""

from __future__ import annotations

from pathlib import Path

import pytest

from jobbrief.rag.report_parser import (
    DEFAULT_CHAPTERS,
    MAX_TABLE_ROWS,
    has_core_sections,
    is_excluded,
    parse_chapters,
    parse_report_file,
    parse_report_xml,
)
from jobbrief.schemas.report import Section

FIXTURE = Path(__file__).parent / "fixtures" / "dart" / "report_sample.xml"


@pytest.fixture(scope="module")
def sections() -> list[Section]:
    return parse_report_file(FIXTURE)


def _by_title(sections: list[Section], title: str) -> Section:
    return next(s for s in sections if s.title == title)


def _all_text(sections: list[Section]) -> str:
    return "\n".join(b.text for s in sections for b in s.blocks)


def test_section_paths_pass_through_library(sections: list[Section]) -> None:
    paths = [s.path for s in sections]
    assert ["I. 회사의 개요", "1. 회사의 개요"] in paths
    assert ["II. 사업의 내용", "1. 사업의 개요"] in paths
    assert ["II. 사업의 내용", "5. 위험관리 및 파생거래"] in paths  # LIBRARY 안에 있었다
    assert ["III. 재무에 관한 사항", "6. 배당에 관한 사항"] in paths


def test_excluded_sections_and_cover_are_dropped(sections: list[Section]) -> None:
    text = _all_text(sections)
    for marker in (
        "표지문구",
        "확인서본문",
        "주석본문",
        "주석하위본문",
        "상세표본문",
        "전문가확인본문",
    ):
        assert marker not in text
    titles = {s.title for s in sections}
    assert not any("주석" in t or "상세표" in t or "확인" in t for t in titles)


def test_include_financial_detail_keeps_notes_and_detail_tables() -> None:
    secs = parse_report_file(FIXTURE, include_financial_detail=True)
    text = _all_text(secs)
    assert "주석본문" in text and "주석하위본문" in text and "상세표본문" in text
    assert "확인서본문" not in text  # 확인서는 항상 제외
    assert ["III. 재무에 관한 사항", "3. 연결재무제표 주석", "3-1. 우발부채"] in [
        s.path for s in secs
    ]


def test_broken_xml_is_tolerated(sections: list[Section]) -> None:
    text = _by_title(sections, "1. 회사의 개요").text
    assert "R&D" in text  # 이스케이프 안 된 &
    assert "<제 목>" in text  # 꺾쇠 텍스트


def test_bold_subheadings_are_tracked(sections: list[Section]) -> None:
    risk = _by_title(sections, "5. 위험관리 및 파생거래")
    subs = [b.subheading for b in risk.blocks]
    assert subs[0] == "가. 재무위험관리정책"  # 문단 앞 굵은 SPAN
    assert risk.blocks[0].text.startswith("가. 재무위험관리정책 당사는")  # 붙어 있던 본문 띄어쓰기
    env = next(b for b in risk.blocks if b.text.startswith("당사는 글로벌"))
    assert env.subheading == "가. 재무위험관리정책 > (환율변동위험)"  # 번호 소제목 아래 이름 소제목
    assert risk.blocks[-1].subheading == "나. 소송 등 우발부채"


def test_tables_are_flattened_and_layout_tables_become_text(sections: list[Section]) -> None:
    risk = _by_title(sections, "5. 위험관리 및 파생거래")
    assert risk.tables == [
        "구 분 | 제57기말\n환율 상승시 | 환율 하락시\n"
        "USD | 435,059 | △435,059\nEUR | 62,325 | △62,325"
    ]
    assert any(b.kind == "text" and b.text == "(단위 : 백만원)" for b in risk.blocks)


def test_large_table_is_truncated() -> None:
    rows = "".join(f"<TR><TD>항목{i}</TD><TD>{i * 1000}</TD><TD>값</TD></TR>" for i in range(60))
    xml = (
        "<BODY><SECTION-1><TITLE>II. 사업의 내용</TITLE><SECTION-2><TITLE>1. 개요</TITLE>"
        f"<TABLE-GROUP><TABLE><TBODY>{rows}</TBODY></TABLE></TABLE-GROUP>"
        "</SECTION-2></SECTION-1></BODY>"
    )
    (table,) = parse_report_xml(xml)[0].tables
    lines = table.split("\n")
    assert len(lines) == MAX_TABLE_ROWS + 1
    assert lines[0] == "항목0 | 0 | 값"
    assert lines[-1] == "… (이하 10행 생략)"


def test_empty_sections_are_omitted(sections: list[Section]) -> None:
    assert "II. 사업의 내용" not in {s.title for s in sections}  # 제목만 있는 장


def test_is_excluded_rules() -> None:
    assert is_excluded(1, "【 대표이사 등의 확인 】")
    assert is_excluded(1, "목 차")
    assert is_excluded(2, "3. 연결재무제표 주석")
    assert is_excluded(2, "4. 재무제표")
    assert is_excluded(1, "XII. 상세표")
    assert not is_excluded(2, "1. 요약재무정보")
    assert not is_excluded(2, "2. 우발부채 등에 관한 사항")
    assert not is_excluded(1, "XII. 상세표", include_financial_detail=True)


def test_has_core_sections(sections: list[Section]) -> None:
    assert has_core_sections(sections)
    assert not has_core_sections([s for s in sections if not s.path[0].startswith("II.")])


def _heading_xml(*paragraphs: str) -> str:
    body = "".join(paragraphs)
    return (
        "<BODY><SECTION-1><TITLE>II. 사업의 내용</TITLE><SECTION-2><TITLE>5. 위험관리</TITLE>"
        f"{body}</SECTION-2></SECTION-1></BODY>"
    )


def _bold(text: str) -> str:
    return f'<P USERMARK="B">{text}</P><P>{text} 본문입니다.</P>'


def test_numbered_headings_stack_into_hierarchy() -> None:
    xml = _heading_xml(
        _bold("가. 재무위험관리"),
        _bold("(1) 시장위험"),
        _bold("①환율"),
        _bold("(2) 신용위험"),  # 같은 단계가 오면 이전 (1)·①을 걷어낸다
        _bold("나. 소송"),  # 상위 단계가 오면 가.·(2)를 걷어낸다
    )
    (section,) = parse_report_xml(xml)
    by_text = {b.text: b.subheading for b in section.blocks}
    assert by_text["가. 재무위험관리 본문입니다."] == "가. 재무위험관리"
    assert by_text["(1) 시장위험 본문입니다."] == "가. 재무위험관리 > (1) 시장위험"
    assert by_text["①환율 본문입니다."] == "가. 재무위험관리 > (1) 시장위험 > ①환율"
    assert by_text["(2) 신용위험 본문입니다."] == "가. 재무위험관리 > (2) 신용위험"
    assert by_text["나. 소송 본문입니다."] == "나. 소송"


def test_inline_two_level_heading_is_split() -> None:
    xml = _heading_xml(
        _bold("나. 주요 재무위험관리 (1) 시장위험"),
        _bold("(3) 유동성위험"),
    )
    (section,) = parse_report_xml(xml)
    by_text = {b.text: b.subheading for b in section.blocks}
    assert by_text["나. 주요 재무위험관리 (1) 시장위험 본문입니다."] == (
        "나. 주요 재무위험관리 > (1) 시장위험"
    )
    assert by_text["(3) 유동성위험 본문입니다."] == "나. 주요 재무위험관리 > (3) 유동성위험"


def test_heading_stack_resets_per_section() -> None:
    xml = (
        "<BODY><SECTION-1><TITLE>II. 사업의 내용</TITLE>"
        f"<SECTION-2><TITLE>1. A</TITLE>{_bold('가. 첫째')}</SECTION-2>"
        "<SECTION-2><TITLE>2. B</TITLE><P>소제목 이전 본문입니다.</P></SECTION-2>"
        "</SECTION-1></BODY>"
    )
    first, second = parse_report_xml(xml)
    assert first.blocks[-1].subheading == "가. 첫째"
    assert second.blocks[0].subheading is None  # 앞 섹션의 소제목이 새어 들어오지 않는다


def test_unnumbered_names_nest_under_numbered_and_replace_each_other() -> None:
    xml = _heading_xml(_bold("(1) 시장위험"), _bold("(환율변동위험)"), _bold("(주가변동위험)"))
    (section,) = parse_report_xml(xml)
    by_text = {b.text: b.subheading for b in section.blocks}
    assert by_text["(환율변동위험) 본문입니다."] == "(1) 시장위험 > (환율변동위험)"
    assert by_text["(주가변동위험) 본문입니다."] == "(1) 시장위험 > (주가변동위험)"


def test_chapters_scope_limits_top_level_sections(sections: list[Section]) -> None:
    scoped = parse_report_file(FIXTURE, chapters=frozenset({"II"}))
    assert {s.path[0] for s in scoped} == {"II. 사업의 내용"}
    both = parse_report_file(FIXTURE, chapters=frozenset({"I", "II"}))
    assert {s.path[0] for s in both} == {"I. 회사의 개요", "II. 사업의 내용"}
    assert {s.path[0] for s in sections} >= {
        "I. 회사의 개요",
        "III. 재무에 관한 사항",
    }  # 기본 None=전체


def test_parse_chapters_spec() -> None:
    assert DEFAULT_CHAPTERS == frozenset({"II", "IV", "XI"})
    assert parse_chapters("II,IV,XI") == DEFAULT_CHAPTERS
    assert parse_chapters("iv, xi") == frozenset({"II", "IV", "XI"})  # II는 항상 포함
    assert parse_chapters("ALL") is None
    with pytest.raises(ValueError):
        parse_chapters("II,XIII")


def test_is_excluded_by_chapter() -> None:
    chapters = frozenset({"II", "IV"})
    assert not is_excluded(1, "II. 사업의 내용", chapters=chapters)
    assert is_excluded(1, "III. 재무에 관한 사항", chapters=chapters)
    assert not is_excluded(2, "1. 요약재무정보", chapters=chapters)  # 장 규칙은 최상위에만 적용
