"""청커: 길이, 겹침, ID, 헤더(소제목 포함), 섹션 경계."""

from __future__ import annotations

from jobbrief.rag.chunker import (
    build_header,
    chunk_sections,
    clean_corp_name,
    overlap_tail,
    split_long,
)
from jobbrief.schemas.report import Block, ReportRef, Section

REF = ReportRef(
    corp_code="00126380",
    corp_name="삼성전자(주)",
    rcept_no="20260310002820",
    rcept_dt="20260310",
    report_nm="사업보고서 (2025.12)",
    bsns_year=2025,
)
SIZE, OVERLAP = 300, 40


def _para(tag: str, n_sentences: int) -> str:
    return " ".join(
        f"{tag}{i}번 문장은 환율과 금리 변동에 따른 위험을 설명합니다." for i in range(n_sentences)
    )


def _section(path: list[str], blocks: list[Block]) -> Section:
    return Section(path=path, title=path[-1], blocks=blocks)


def test_header_has_company_year_path_and_subheading() -> None:
    header = build_header(REF, ["II. 사업의 내용", "5. 위험관리 및 파생거래"], "가. 시장위험")
    assert header == "[삼성전자 | 2025 | II. 사업의 내용 > 5. 위험관리 및 파생거래 > 가. 시장위험]"
    assert build_header(REF, ["I. 회사의 개요"], None) == "[삼성전자 | 2025 | I. 회사의 개요]"
    assert clean_corp_name("주식회사 한빛 소프트") == "한빛 소프트"


def test_chunk_ids_and_embed_text() -> None:
    secs = [
        _section(["A", "a1"], [Block(kind="text", text=_para("가", 12), subheading="가. 소제목")]),
        _section(["A", "a2"], [Block(kind="text", text="짧은 본문입니다.")]),
    ]
    chunks = chunk_sections(secs, REF, size=SIZE, overlap=OVERLAP)
    assert len(chunks) >= 3
    assert [c.chunk_id for c in chunks][0] == "20260310002820:0:0"
    assert chunks[-1].chunk_id == f"20260310002820:1:{chunks[-1].chunk_index}"
    first = chunks[0]
    assert first.subheading == "가. 소제목"
    assert first.header == "[삼성전자 | 2025 | A > a1 > 가. 소제목]"
    assert first.embed_text == f"{first.header}\n{first.text}"


def test_chunk_length_is_bounded() -> None:
    secs = [_section(["A", "a1"], [Block(kind="text", text=_para("긴", 60))])]
    chunks = chunk_sections(secs, REF, size=SIZE, overlap=OVERLAP)
    assert len(chunks) > 3
    assert all(len(c.text) <= SIZE + OVERLAP for c in chunks)
    # 마지막 조각 말고는 목표 크기의 상당 부분을 채운다
    assert all(len(c.text) >= SIZE * 0.5 for c in chunks[:-1])


def test_consecutive_chunks_in_a_section_overlap() -> None:
    secs = [_section(["A", "a1"], [Block(kind="text", text=_para("겹", 40))])]
    chunks = chunk_sections(secs, REF, size=SIZE, overlap=OVERLAP)
    assert len(chunks) > 2
    for prev, nxt in zip(chunks, chunks[1:], strict=False):
        tail = overlap_tail(prev.text, OVERLAP)
        assert 0 < len(tail) <= OVERLAP
        assert nxt.text.startswith(tail)


def test_no_overlap_or_merge_across_sections() -> None:
    secs = [
        _section(["A", "a1"], [Block(kind="text", text=_para("하나", 30))]),
        _section(["A", "a2"], [Block(kind="text", text=_para("둘", 30))]),
    ]
    chunks = chunk_sections(secs, REF, size=SIZE, overlap=OVERLAP)
    first_of_second = next(c for c in chunks if c.section_index == 1)
    assert first_of_second.text.startswith("둘0번")
    assert all(c.section_path == ["A", "a1"] for c in chunks if c.section_index == 0)


def test_subheading_change_is_a_soft_boundary() -> None:
    secs = [
        _section(
            ["A", "a1"],
            [
                Block(kind="text", text=_para("시장", 4), subheading="가. 시장위험"),
                Block(kind="text", text=_para("신용", 4), subheading="나. 신용위험"),
            ],
        )
    ]
    chunks = chunk_sections(secs, REF, size=SIZE, overlap=OVERLAP)  # 첫 문단이 size의 40%를 넘는다
    assert [c.subheading for c in chunks][:2] == ["가. 시장위험", "나. 신용위험"]
    assert "신용0번" not in chunks[0].text  # 충분히 찬 뒤 소제목이 바뀌면 끊는다


def test_tiny_subheading_sections_are_merged() -> None:
    secs = [
        _section(
            ["A", "a1"],
            [
                Block(kind="text", text="(환율)", subheading="(환율)"),
                Block(kind="text", text="환율 설명입니다.", subheading="(환율)"),
                Block(kind="text", text="(금리)", subheading="(금리)"),
                Block(kind="text", text="금리 설명입니다.", subheading="(금리)"),
            ],
        )
    ]
    chunks = chunk_sections(secs, REF, size=SIZE, overlap=OVERLAP)
    assert len(chunks) == 1  # 짧아서 소제목마다 끊지 않는다
    assert chunks[0].subheading == "(환율)"  # 청크 시작 위치의 소제목


def test_short_tail_is_merged_into_previous_chunk() -> None:
    body = _para("꼬", 7)
    secs = [_section(["A", "a1"], [Block(kind="text", text=body), Block(kind="text", text="끝.")])]
    chunks = chunk_sections(secs, REF, size=len(body) + 10, overlap=OVERLAP)
    assert len(chunks) == 1
    assert chunks[0].text.endswith("끝.")


def test_split_long_prefers_sentence_and_line_boundaries() -> None:
    text = _para("문", 20)
    pieces = split_long(text, 200)
    assert all(len(p) <= 200 for p in pieces)
    assert all(p.endswith("설명합니다.") for p in pieces)  # 문장 중간에서 끊지 않는다
    table = "\n".join(f"행{i} | {i * 100} | 값" for i in range(40))
    rows = split_long(table, 120)
    assert all(len(r) <= 120 for r in rows)
    assert "\n".join(rows).count("행") == 40
    assert len(split_long("가" * 500, 200)) == 3  # 경계가 없으면 글자 수로 자른다


def test_overlap_tail_respects_word_boundary() -> None:
    assert overlap_tail("앞 문장입니다. 뒤 문장입니다", 8) == "뒤 문장입니다"
    assert overlap_tail("짧음", 10) == "짧음"
    assert overlap_tail("아무 글", 0) == ""
