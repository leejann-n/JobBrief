import re
from pathlib import Path

import pytest

from jobbrief.llm.prompt_loader import PROMPTS_DIR, PromptError, load_prompt

SAMPLE = """---
name: sample
version: 2
description: 테스트용 프롬프트
---
# System
당신은 {{role}} 입니다. 예시: {"a": 1}

# User
공고: {{posting}}
"""


def _write(tmp_path: Path, text: str = SAMPLE, name: str = "sample.md") -> None:
    (tmp_path / name).write_text(text, encoding="utf-8")


def test_substitution_and_blocks(tmp_path: Path) -> None:
    _write(tmp_path)
    p = load_prompt("sample.md", prompts_dir=tmp_path, role="분석가", posting="백엔드")
    assert p.system == '당신은 분석가 입니다. 예시: {"a": 1}'
    assert p.user == "공고: 백엔드"


def test_frontmatter_removed_and_in_meta(tmp_path: Path) -> None:
    _write(tmp_path)
    p = load_prompt("sample.md", prompts_dir=tmp_path, role="x", posting="y")
    assert p.meta == {"name": "sample", "version": 2, "description": "테스트용 프롬프트"}
    assert "---" not in p.system + p.user
    assert "name:" not in p.system + p.user


def test_missing_variable_raises(tmp_path: Path) -> None:
    _write(tmp_path)
    with pytest.raises(PromptError, match="누락"):
        load_prompt("sample.md", prompts_dir=tmp_path, role="x")


def test_unused_variable_raises(tmp_path: Path) -> None:
    _write(tmp_path)
    with pytest.raises(PromptError, match="사용되지 않은"):
        load_prompt("sample.md", prompts_dir=tmp_path, role="x", posting="y", extra="z")


def test_korean_not_garbled(tmp_path: Path) -> None:
    _write(tmp_path)
    p = load_prompt("sample.md", prompts_dir=tmp_path, role="데이터 분석가", posting="서울 근무 ✓")
    assert "데이터 분석가" in p.system
    assert p.user == "공고: 서울 근무 ✓"
    assert p.meta["description"] == "테스트용 프롬프트"


def test_utf8_bom_tolerated(tmp_path: Path) -> None:
    (tmp_path / "bom.md").write_bytes(SAMPLE.encode("utf-8-sig"))
    p = load_prompt("bom.md", prompts_dir=tmp_path, role="가", posting="나")
    assert p.meta["name"] == "sample"


def test_missing_system_block(tmp_path: Path) -> None:
    _write(tmp_path, "---\nname: x\n---\n본문만", "bad.md")
    with pytest.raises(PromptError):
        load_prompt("bad.md", prompts_dir=tmp_path)


def test_all_repo_prompts_load() -> None:
    files = [f for f in PROMPTS_DIR.rglob("*.md") if f.name != "README.md"]
    assert files
    for f in files:
        rel = f.relative_to(PROMPTS_DIR).as_posix()
        text = f.read_text(encoding="utf-8")
        names = set(re.findall(r"\{\{(\w+)\}\}", text))
        p = load_prompt(rel, **{n: f"값_{n}" for n in names})
        assert p.meta.get("name"), rel
        assert p.system, rel
        assert "�" not in p.system + p.user, rel
        assert "{{" not in p.system + p.user, rel
