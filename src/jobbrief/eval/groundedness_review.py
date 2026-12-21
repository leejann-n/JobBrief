"""E4 사람 표본 점검: 점검 시트 생성과 judge-사람 일치율 계산(LLM 호출 없음).

- 표본: judge가 supported가 아니라고 본 항목(최대 `MAX_NON_SUPPORTED`개)과, supported로 본 항목 중
  무작위 추출분을 합쳐 `SAMPLE_SIZE`개 안팎. 시드는 고정이다. judge가 관대해서 점수가 부풀었는지
  보려면 supported 표본이 꼭 필요하다.
- 시트 컬럼 순서: 사람이 judge 판정을 먼저 보고 영향받지 않도록 judge 판정은 맨 뒤에 둔다.
- 사람은 judge 열이 없고 청크를 자르지 않은 `*_blind.csv`에 판정을 적는다. 채점할 때 item_id로
  원본 시트와 합친다(안 맞는 id가 있으면 오류).
- 표본은 non-supported를 더 많이 뽑은 층화 표본이라 일치율은 전체 항목의 일치율이 아니다.
- 일치율 기준(≥ 0.8)은 시트를 보기 전에 고정했다.
"""

from __future__ import annotations

import csv
import random
from collections import Counter
from pathlib import Path

from jobbrief.analysis.risk import (
    MAX_DIRECTION_CHUNKS,
    MAX_RISK_CHUNKS,
    ChunkRetriever,
    _top,
)
from jobbrief.eval.common import SuiteResult, today_str
from jobbrief.eval.groundedness import ItemRecord
from jobbrief.schemas.report import RetrievedChunk

SAMPLE_SIZE = 15
MAX_NON_SUPPORTED = 8
SEED = 20261215
AGREEMENT_TARGET = 0.8
CHUNK_CHARS = 1500
COLUMNS = [
    "item_id",
    "corp_name",
    "kind",
    "title",
    "description",
    "cited_chunks",
    "human_verdict",
    "human_note",
    "judge_verdict",
    "judge_claims",
]
BLIND_COLUMNS = [c for c in COLUMNS if not c.startswith("judge_")]
BLIND_SUFFIX = "_blind"
NON_INDEPENDENT_MARK = "비독립"
VERDICTS = {"supported", "partially_supported", "unsupported"}
_ALIASES = {"partial": "partially_supported"}


def sample_for_review(
    records: list[ItemRecord],
    *,
    n: int = SAMPLE_SIZE,
    max_non_supported: int = MAX_NON_SUPPORTED,
    seed: int = SEED,
) -> list[ItemRecord]:
    """judge 판정이 있는 항목에서 점검 표본을 뽑는다(같은 입력·시드면 같은 결과)."""
    rng = random.Random(seed)
    judged = sorted((r for r in records if r.verdict is not None), key=lambda r: r.item_id)
    non_sup = [r for r in judged if r.verdict != "supported"]
    sup = [r for r in judged if r.verdict == "supported"]
    take_non = rng.sample(non_sup, min(len(non_sup), max_non_supported))
    take_sup = rng.sample(sup, min(len(sup), max(n - len(take_non), 0)))
    return sorted([*take_non, *take_sup], key=lambda r: r.item_id)


def write_review_sheet(
    path: Path, sample: list[ItemRecord], chunk_texts: dict[str, list[str]]
) -> bool:
    """점검 시트(CSV, Excel용 BOM)를 쓴다. 이미 있으면 사람 입력을 지키려고 덮어쓰지 않는다."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        for r in sample:
            chunks = _sheet_texts(r, chunk_texts, truncate=True)
            claims = "\n".join(
                f"{c.verdict}: {c.claim}" + (f" — {c.note}" if c.note else "") for c in r.claims
            )
            writer.writerow(
                {
                    "item_id": r.item_id,
                    "corp_name": r.corp_name,
                    "kind": r.kind,
                    "title": r.title,
                    "description": r.description,
                    "cited_chunks": chunks,
                    "human_verdict": "",
                    "human_note": "",
                    "judge_verdict": r.verdict,
                    "judge_claims": claims,
                }
            )
    return True


def blind_path_for(sheet: Path) -> Path:
    """원본 시트 경로에서 blind 시트 경로를 만든다(`x.csv` → `x_blind.csv`)."""
    return sheet.with_name(f"{sheet.stem}{BLIND_SUFFIX}{sheet.suffix}")


def original_path_for(blind: Path) -> Path:
    """blind 시트 경로에서 원본 시트 경로를 만든다. blind 이름이 아니면 ValueError."""
    if not blind.stem.endswith(BLIND_SUFFIX):
        raise ValueError(f"blind 시트 이름이 '{BLIND_SUFFIX}.csv'로 끝나야 합니다: {blind.name}")
    return blind.with_name(f"{blind.stem[: -len(BLIND_SUFFIX)]}{blind.suffix}")


def _sheet_texts(r: ItemRecord, chunk_texts: dict[str, list[str]], *, truncate: bool) -> str:
    texts = chunk_texts.get(r.item_id, [])
    return "\n---\n".join(t[:CHUNK_CHARS] if truncate else t for t in texts)


def write_blind_sheet(
    path: Path, sample: list[ItemRecord], chunk_texts: dict[str, list[str]]
) -> bool:
    """judge 열이 없고 청크를 자르지 않은 점검용 사본을 쓴다. 이미 있으면 덮어쓰지 않는다."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=BLIND_COLUMNS)
        writer.writeheader()
        for r in sample:
            writer.writerow(
                {
                    "item_id": r.item_id,
                    "corp_name": r.corp_name,
                    "kind": r.kind,
                    "title": r.title,
                    "description": r.description,
                    "cited_chunks": _sheet_texts(r, chunk_texts, truncate=False),
                    "human_verdict": "",
                    "human_note": "",
                }
            )
    return True


def rebuild_chunk_texts(
    records: list[ItemRecord], retriever: ChunkRetriever
) -> dict[str, list[str]]:
    """저장된 항목의 인용 청크 전문을 검색으로 복원한다(LLM 호출 없음).

    `analyze_risks_traced`와 같은 검색·상한으로 청크 풀을 다시 만들고 `chunk_ids`로 찾는다.
    풀에 없는 id가 있으면 조용히 넘기지 않고 ValueError를 낸다.
    """
    pools: dict[str, dict[str, RetrievedChunk]] = {}
    out: dict[str, list[str]] = {}
    for r in records:
        code = r.item_id.split(":", 1)[0]
        if code not in pools:
            risks = _top(retriever.retrieve_risks(code), MAX_RISK_CHUNKS)
            taken = {c.chunk_id for c in risks}
            direction = _top(
                [c for c in retriever.retrieve_direction(code) if c.chunk_id not in taken],
                MAX_DIRECTION_CHUNKS,
            )
            pools[code] = {c.chunk_id: c for c in [*risks, *direction]}
        pool = pools[code]
        missing = [x for x in r.chunk_ids if x not in pool]
        if missing:
            raise ValueError(f"{r.item_id}: 청크 풀에 없는 id {missing} (색인이 바뀌었을 수 있음)")
        out[r.item_id] = [
            f"[{c.chunk_id}] ({c.location}) {c.text.strip()}"
            for c in (pool[x] for x in r.chunk_ids)
        ]
    return out


def _read_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        return list(reader.fieldnames or []), list(reader)


def _merge_blind(blind_rows: list[dict[str, str]], original: Path) -> list[dict[str, str]]:
    """blind 행에 원본의 judge 열을 item_id로 붙인다. id가 안 맞으면 ValueError."""
    if not original.exists():
        raise ValueError(f"원본 시트가 없습니다: {original}")
    _, orig_rows = _read_rows(original)
    orig_ids = [r["item_id"] for r in orig_rows]
    blind_ids = [r["item_id"] for r in blind_rows]
    dup = sorted({i for ids in (blind_ids, orig_ids) for i, n in Counter(ids).items() if n > 1})
    only_blind = sorted(set(blind_ids) - set(orig_ids))
    only_orig = sorted(set(orig_ids) - set(blind_ids))
    if dup or only_blind or only_orig:
        raise ValueError(
            "blind 시트와 원본 시트의 item_id가 맞지 않습니다: "
            f"blind에만 있음={only_blind}, 원본에만 있음={only_orig}, blind 중복={dup}"
        )
    by_id = {r["item_id"]: r for r in orig_rows}
    return [{**r, "judge_verdict": by_id[r["item_id"]]["judge_verdict"]} for r in blind_rows]


def _norm(value: str) -> str:
    v = value.strip().lower()
    return _ALIASES.get(v, v)


def _agreement_metrics(
    pairs: list[tuple[str, str, str]], prefix: str
) -> dict[str, float | int | bool | None]:
    """(사람, judge, item_id) 쌍에서 일치율·오지지율을 계산한다. 키 앞에 prefix를 붙인다."""
    n = len(pairs)
    rate = sum(h == j for h, j, _ in pairs) / n if n else None
    judge_sup = [h for h, j, _ in pairs if j == "supported"]
    false_sup = sum(h == "unsupported" for h in judge_sup)
    return {
        f"{prefix}reviewed_items": n,
        f"{prefix}judge_human_agreement": rate,
        f"{prefix}passed": None if rate is None else rate >= AGREEMENT_TARGET,
        f"{prefix}judge_supported_reviewed": len(judge_sup),
        f"{prefix}judge_false_support_rate": false_sup / len(judge_sup) if judge_sup else None,
    }


def evaluate_review(path: Path, original: Path | None = None) -> SuiteResult:
    """채워진 점검 시트에서 judge-사람 일치율을 계산한다. 사람 판정이 빈 행은 건너뛴다.

    `path`가 blind 시트(judge 열 없음)면 원본(`original`, 기본은 이름에서 유추)과 item_id로
    합쳐 채점한다. item_id가 하나라도 안 맞으면 ValueError.
    """
    fields, rows = _read_rows(path)
    if "judge_verdict" not in fields:
        rows = _merge_blind(rows, original or original_path_for(path))
    filled = [r for r in rows if r.get("human_verdict", "").strip()]
    bad = [r["item_id"] for r in filled if _norm(r["human_verdict"]) not in VERDICTS]
    if bad:
        raise ValueError(f"human_verdict는 supported/partial/unsupported 중 하나여야 합니다: {bad}")
    pairs = [(_norm(r["human_verdict"]), r["judge_verdict"], r["item_id"]) for r in filled]
    indep = [
        (_norm(r["human_verdict"]), r["judge_verdict"], r["item_id"])
        for r in filled
        if NON_INDEPENDENT_MARK not in r.get("human_note", "")
    ]
    n = len(pairs)
    metrics: dict[str, float | int | bool | None] = {"sheet_rows": len(rows)}
    metrics |= _agreement_metrics(pairs, "")
    metrics |= _agreement_metrics(indep, "independent_")
    metrics["agreement_target"] = AGREEMENT_TARGET
    non_indep_ids = sorted({i for _, _, i in pairs} - {i for _, _, i in indep})
    failures = [{"item_id": i, "human": h, "judge": j} for h, j, i in pairs if h != j]
    return SuiteResult(
        suite="groundedness_review",
        run_date=today_str(),
        metrics=metrics,
        failures=failures,
        config={"sheet": str(path), "seed": SEED, "sample_size": SAMPLE_SIZE},
        notes=[
            "표본은 non-supported를 많이 뽑은 층화 표본이라 일치율은 전체 항목의 일치율이 아니다.",
            f"표본 {n}개라 1건 차이가 {1 / n:.2f}이다." if n else "사람 판정이 아직 없다.",
            f"human_note에 '{NON_INDEPENDENT_MARK}'이 있는 행은 judge 메모를 본 뒤 판정해 독립이 "
            f"아니다: {non_indep_ids}. independent_* 지표는 이 행을 뺀 값이다.",
        ],
    )
