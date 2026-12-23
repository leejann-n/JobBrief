"""생성 결과(data/user)를 읽기 전용 데모 데이터(data/demo)로 옮기고 검사한다.

브리프·서류·면접 결과를 CLI로 만든 뒤, 저장소에 올릴 예시만 골라 복사한다. 복사하면서 사업보고서
인용 조각을 200자 이하로 다듬고(이미 200자 이하면 그대로), 스키마·위험 패턴(경로·키·이메일·
전화번호·네이버)·뉴스 인용·질문 세트 일치를 검사해 통계와 함께 출력한다. 문제가 있으면 종료 코드 1.
실행 환경의 사용자·홈 폴더·git 이름도 실행 때만 읽어 검사한다(코드에는 적지 않는다).

예) uv run python scripts/build_demo_data.py \
      --brief 삼성전자-반도체-공정-데이터-분석-신입-20261221 \
      --brief 가상식품-브랜드-마케팅-담당자-20261221
"""

from __future__ import annotations

import argparse
import getpass
import json
import shutil
import statistics
import subprocess
import sys
from pathlib import Path
from typing import Any

from jobbrief.config import get_settings
from jobbrief.demo_data import find_snippets, trim_snippets, validate_demo_dir
from jobbrief.schemas.report import SNIPPET_MAX

FOLDERS = ("briefs", "documents", "interview")


def _git_value(key: str) -> str:
    try:
        out = subprocess.run(
            ["git", "config", key], capture_output=True, text=True, encoding="utf-8", check=False
        )
    except OSError:
        return ""
    return out.stdout.strip()


def _environment_names() -> list[str]:
    """이 PC의 사용자·홈 폴더·git 이름. 데모 데이터에 남아 있으면 안 되는 개인 식별 문자열."""
    names = {getpass.getuser(), Path.home().name, _git_value("user.name")}
    email = _git_value("user.email")
    names |= {email, email.split("@")[0] if email else ""}
    return sorted(n for n in names if len(n) >= 3)


def _source_files(src: Path, brief_id: str) -> list[tuple[str, Path]]:
    """브리프 하나에 딸린 파일(폴더, 경로). 브리프 JSON은 필수, 나머지는 있으면 가져온다."""
    brief = src / "briefs" / f"{brief_id}.json"
    if not brief.is_file():
        raise SystemExit(f"브리프를 찾을 수 없습니다: {brief}")
    files = [("briefs", brief)]
    docs, iv = src / "documents", src / "interview"
    files += [("documents", p) for p in sorted(docs.glob(f"{brief_id}.*.json"))]
    interview = iv / f"{brief_id}.interview.json"
    if interview.is_file():
        files.append(("interview", interview))
        set_id = json.loads(interview.read_text(encoding="utf-8")).get("set_id", "")
        # 현재 질문 세트의 답변 피드백만(옛 세트는 화면에 안 보인다)
        files += [("interview", p) for p in sorted(iv.glob(f"{brief_id}.answer-*.{set_id}.json"))]
        # 모의 면접은 현재 질문 세트에서 끝난 가장 최근 한 판만(저장 이름의 시각 순서)
        mocks = [
            p
            for p in sorted(iv.glob(f"{brief_id}.mock-*.json"))
            if (rec := json.loads(p.read_text(encoding="utf-8"))).get("set_id") == set_id
            and rec.get("finished")
        ]
        files += [("interview", p) for p in mocks[-1:]]
    return files


def _copy_trimmed(source: Path, target: Path) -> int:
    """JSON을 읽어 긴 인용 조각을 자르고 저장한다. 자른 개수를 돌려준다."""
    data = json.loads(source.read_text(encoding="utf-8-sig"))
    trimmed = trim_snippets(data)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return trimmed


def _print_stats(out: Path, trimmed: int) -> None:
    lengths: list[int] = []
    refs: set[str] = set()
    for path in sorted(out.rglob("*.json")):
        data: Any = json.loads(path.read_text(encoding="utf-8"))
        snippets = find_snippets(data)
        lengths += [len(s) for s in snippets]
        if snippets:
            print(f"  {path.relative_to(out).as_posix()}: 인용 조각 {len(snippets)}개")
        refs |= {d["ref"] for d in _refs(data)}
    if not lengths:
        print("인용 조각 없음")
        return
    edges = (50, 100, 150, SNIPPET_MAX)
    bounds = list(zip((0, *edges[:-1]), edges, strict=True))  # (0,50], (50,100], ...
    buckets = [sum(lo < n <= hi for n in lengths) for lo, hi in bounds]
    print(
        f"인용 조각 {len(lengths)}개(서로 다른 청크 {len(refs)}개): 최소 {min(lengths)}자 · "
        f"중앙값 {statistics.median(lengths):.0f}자 · 평균 {statistics.mean(lengths):.0f}자 · "
        f"최대 {max(lengths)}자 · 합계 {sum(lengths):,}자"
    )
    print(
        "  분포(자): "
        + " · ".join(f"{lo + 1}~{hi} {n}개" for (lo, hi), n in zip(bounds, buckets, strict=True))
    )
    print(f"  {SNIPPET_MAX}자 초과로 잘라낸 조각: {trimmed}개")


def _refs(data: Any) -> list[dict[str, Any]]:
    """인용(`snippet`이 있는 객체) 목록."""
    found: list[dict[str, Any]] = []
    stack = [data]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if isinstance(item.get("snippet"), str) and "ref" in item:
                found.append(item)
            stack += list(item.values())
        elif isinstance(item, list):
            stack += item
    return found


def main() -> int:
    """CLI 진입점."""
    settings = get_settings()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--brief", action="append", required=True, help="브리프 ID(여러 번 가능)")
    parser.add_argument("--src", type=Path, default=settings.user_dir, help="생성 결과 폴더")
    parser.add_argument("--out", type=Path, default=settings.demo_data_dir, help="데모 폴더")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]

    plan = [item for brief_id in args.brief for item in _source_files(args.src, brief_id)]
    for folder in FOLDERS:  # inputs/ 등 손으로 둔 파일은 건드리지 않는다
        shutil.rmtree(args.out / folder, ignore_errors=True)
    trimmed = 0
    for folder, path in plan:
        trimmed += _copy_trimmed(path, args.out / folder / path.name)
        print(f"복사: {folder}/{path.name}")
    experiences = args.src / "experiences.json"
    if experiences.is_file():
        trimmed += _copy_trimmed(experiences, args.out / "experiences.json")
        print("복사: experiences.json")

    print("\n== 인용 길이")
    _print_stats(args.out, trimmed)
    problems = validate_demo_dir(args.out, _environment_names())
    print("\n== 검사(스키마·인용 200자·위험 패턴·뉴스·질문 세트·고아 파일)")
    if problems:
        print(f"문제 {len(problems)}건:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("문제 없음")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
