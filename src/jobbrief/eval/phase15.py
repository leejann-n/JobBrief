"""Phase 15 평가: E9-b2(구조 제안)와 J6(질문 전제). 사전 등록: `docs/EVALUATION.md`.

`run_b2`·`run_questions`만 LLM을 부른다. 결과는 호출마다 저장해 중간에 멈춰도 이어서 한다.
"""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Any

from jobbrief.analysis.experience import ExperienceStore
from jobbrief.analysis.news_policy import strip_news
from jobbrief.eval.mock_e9 import AXES, KINDS, ROUNDS, Fixtures, review_one
from jobbrief.interview.premise import has_premise_expression, unverified_premise
from jobbrief.interview.questions import generate_questions
from jobbrief.interview.review import check_structure
from jobbrief.llm.client import LLMClient
from jobbrief.schemas.brief import JobBrief
from jobbrief.schemas.experience import Experience
from jobbrief.schemas.interview import InterviewQuestion

B2_LINE = (
    "- structure_suggestion의 각 단계는 명사구 한 줄로 쓰고 80자를 넘기지 않습니다. "
    "완성된 문장으로 쓰지 않습니다."
)
V1_REVIEWER_SHA = "17aae767bc4e99f32e7eaa2533539dce5dc80397e378346c0ca2968871221660"
SETS_PER_BRIEF = 2
SAMPLE_SIZE = 15
ANSWERS = ("예", "아니오")
B2_COUNT = 48


def prompt_is_v1_plus_registered_line(text: str) -> bool:
    """answer_reviewer가 'v1 + 등록된 한 줄(버전 2)'인지(해시는 LF 정규화 기준)."""
    lines = text.replace("\r\n", "\n").split("\n")
    if lines.count(B2_LINE) != 1 or lines.count("version: 2") != 1:
        return False
    lines.remove(B2_LINE)
    lines[lines.index("version: 2")] = "version: 1"
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest() == V1_REVIEWER_SHA


def _load(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text("utf-8")) if path.exists() else []


def _save(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class _Recorder:
    """응답마다 구조 제안을 기록하는 얇은 래퍼(첫 응답의 경고와 재요청 여부를 센다)."""

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner
        self.structures: list[list[str]] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def complete_json(self, system: str, user: str, schema: type, **kw: Any) -> Any:
        out = self._inner.complete_json(system, user, schema, **kw)
        self.structures.append([s.strip() for s in out.structure_suggestion if s.strip()])
        return out


def run_b2(fx: Fixtures, llm: LLMClient, out: Path, reps: int = ROUNDS) -> list[dict[str, Any]]:
    """E9-b2: E9-b와 같은 8쌍 × 2종 × 3회. 첫 응답 경고와 재요청 여부를 함께 남긴다."""
    rows = _load(out)
    done = {(r["rep"], r["question_id"], r["kind"]) for r in rows}
    for rep in range(1, reps + 1):
        for item in fx.inputs["items"]:
            for kind in KINDS:
                if (rep, item["question_id"], kind) in done:
                    continue
                recorder = _Recorder(llm)
                row = review_one(fx, item["question_id"], kind, recorder, rep=rep)  # type: ignore[arg-type]
                row["first_warnings"] = check_structure(recorder.structures[0])
                row["retried"] = bool(row["first_warnings"])
                rows.append(row)
                _save(out, rows)
    return rows


def _means(rows: list[dict[str, Any]]) -> dict[str, float]:
    return {a: round(sum(r["scores"][a] for r in rows) / len(rows), 3) for a in AXES}


def analyze_c4(
    rows: list[dict[str, Any]], baseline: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """최종 출력의 구조 경고가 0건이면 충족. 48건이 안 되면 미정."""
    warned = sum(1 for r in rows if r["c4_warnings"])
    verdict = "미정" if len(rows) < B2_COUNT else "충족" if not warned else "미충족"
    out: dict[str, Any] = {
        "verdict": verdict,
        "rows": len(rows),
        "final_warned": warned,
        "first_warned": sum(1 for r in rows if r.get("first_warnings")),
        "retries": sum(1 for r in rows if r.get("retried")),
        "cost_per_review": round(sum(r["cost"] for r in rows) / len(rows), 5) if rows else None,
    }
    if rows and baseline:
        now, before = _means(rows), _means(baseline)
        out["score_diff"] = {a: round(now[a] - before[a], 3) for a in AXES}
    return out


def _experiences(root: Path) -> list[Experience]:
    return ExperienceStore(root / "data" / "demo" / "experiences.json").load()


def load_demo_briefs(root: Path) -> list[JobBrief]:
    """데모 브리프(가상 공고) 2개를 파일 이름 순으로."""
    paths = sorted((root / "data" / "demo" / "briefs").glob("*.json"))
    return [strip_news(JobBrief.model_validate_json(p.read_text("utf-8-sig"))) for p in paths]


def run_questions(
    briefs: list[JobBrief], root: Path, llm: LLMClient, out: Path
) -> list[dict[str, Any]]:
    """브리프마다 2세트를 만든다. 순서는 (브리프 A 1, B 1, A 2, B 2)."""
    rows = _load(out)
    done = {(r["brief"], r["rep"]) for r in rows}
    experiences = _experiences(root)
    for rep in range(1, SETS_PER_BRIEF + 1):
        for index, brief in enumerate(briefs):
            if (index, rep) in done:
                continue
            result = generate_questions(brief, experiences, llm=llm)
            rows.append(
                {
                    "brief": index,
                    "brief_id": brief.id,
                    "rep": rep,
                    "questions": [q.model_dump(mode="json") for q in result.questions],
                    "notes": result.notes,
                }
            )
            _save(out, rows)
    return rows


def human_sample(sets: list[dict[str, Any]], size: int = SAMPLE_SIZE) -> list[dict[str, Any]]:
    """세트를 번갈아 가며 전제 표현이 있는 질문부터, 모자라면 나머지로 `size`건."""
    picked: list[dict[str, Any]] = []
    for wanted in (True, False):
        queues = [
            [
                {"set": i, "id": q["id"], "question": q["question"]}
                for q in sorted(s["questions"], key=lambda q: q["id"])
                if has_premise_expression(q["question"]) is wanted
            ]
            for i, s in enumerate(sets)
        ]
        while len(picked) < size and any(queues):
            for queue in queues:
                if queue and len(picked) < size:
                    picked.append(queue.pop(0))
    return picked


def experience_summary(experiences: list[Experience]) -> str:
    """판정 근거: 항목당 1줄(제목·역할·수치·전공·기간). 수치는 숫자가 든 행동·결과 문장이다."""
    lines = []
    for e in experiences:
        numbers = [t for t in (*e.actions, *e.results) if any(c.isdigit() for c in t)]
        parts = [e.title]
        if e.role:
            parts.append(f"역할: {e.role}")
        if numbers:
            parts.append(f"수치: {', '.join(numbers)}")
        if e.type == "education" and e.skills:
            parts.append(f"전공: {', '.join(e.skills)}")
        parts.append(f"기간: {e.period or '기록 없음'}")
        lines.append(" · ".join(parts))
    return "\n".join(lines)


def build_sheet(sets: list[dict[str, Any]], root: Path, out_dir: Path) -> dict[str, Path]:
    """사람 판정 시트(질문·기준 경험), 경험 전체, 대응표를 만든다. 코드 경고는 넣지 않는다."""
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "sheet": out_dir / "j6_sheet.csv",
        "experiences": out_dir / "experiences.json",
        "map": out_dir / "j6_map.json",
    }
    sample = human_sample(sets)
    with paths["sheet"].open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["no", "question", "기준 경험", "premise_yes_no"])
        writer.writeheader()
        basis = experience_summary(_experiences(root))  # 두 데모 브리프의 인물은 같다
        for no, item in enumerate(sample, 1):
            writer.writerow(
                {"no": no, "question": item["question"], "기준 경험": basis, "premise_yes_no": ""}
            )
    paths["experiences"].write_text(
        (root / "data" / "demo" / "experiences.json").read_text("utf-8-sig"), "utf-8"
    )
    mapping = [{"no": n, "set": s["set"], "id": s["id"]} for n, s in enumerate(sample, 1)]
    _save(paths["map"], mapping)
    return paths


def code_warnings(sets: list[dict[str, Any]], root: Path) -> set[tuple[int, str]]:
    """코드 경고가 붙는 (세트 번호, 질문 번호)."""
    experiences = _experiences(root)
    briefs = load_demo_briefs(root)
    return {
        (i, q["id"])
        for i, s in enumerate(sets)
        for q in s["questions"]
        if unverified_premise(
            InterviewQuestion.model_validate(q), experiences, briefs[s["brief"]].posting
        )
    }


def analyze_j6(
    human: Path, sets: list[dict[str, Any]], mapping: Path, root: Path | None = None
) -> dict[str, Any]:
    """사람 판정 15건이 모두 있어야 판정한다. 하나라도 없으면 미정."""
    keys = {m["no"]: (m["set"], m["id"]) for m in _load(mapping)}
    with human.open(encoding="utf-8-sig", newline="") as f:
        answers = {int(r["no"]): r["premise_yes_no"].strip() for r in csv.DictReader(f)}
    complete = len(keys) == SAMPLE_SIZE and all(answers.get(no) in ANSWERS for no in keys)
    yes = sum(1 for no in keys if answers.get(no) == "예")
    out: dict[str, Any] = {
        "verdict": "미정" if not complete else "충족" if not yes else "미충족",
        "human_answered": sum(1 for no in keys if answers.get(no) in ANSWERS),
        "human_yes": yes,
    }
    if root is not None:
        warned = code_warnings(sets, root)
        out["code_warned_all"] = len(warned)
        out["questions_all"] = sum(len(s["questions"]) for s in sets)
        out["agree"] = sum(
            1
            for no, key in keys.items()
            if answers.get(no) in ANSWERS and (answers[no] == "예") == (key in warned)
        )
    return out
