# %% [markdown]
# # Phase 14 — 평가 데이터 분석 (1부: 무료 재분석, 탐색적)
#
# 저장소에 커밋된 평가 결과 파일만 읽습니다(LLM·네트워크·DB 호출 없음, 파일을 고치지 않음).
# 이 부분은 **이미 결과를 본 자료의 재분석이라 탐색적**이고, 해석 임계를 두지 않았습니다.
# 통계 방법은 `docs/EVALUATION.md` "Phase 14 사전 등록"에 고정한 대로입니다
# (Wilson 95% 구간, 부트스트랩 B=10,000·시드 20261222, Fisher 정확검정, 다중비교 보정 없음).
# 사전 등록 가설(R1~R7)을 검정하는 새 반복 실행은 2부에서 다룹니다.
#
# **읽는 법**: 대부분 표본이 작아서(실행 1회, 항목 수십 개) 구간이 넓습니다.
# "차이 없음"이 아니라 "이 표본으로는 구별되지 않음"으로 읽어야 합니다.

# %%
from __future__ import annotations

import statistics
from pathlib import Path

import matplotlib.pyplot as plt
from IPython.display import Markdown, display
from matplotlib import font_manager

from jobbrief.eval_analysis import analyses as an
from jobbrief.eval_analysis import phase14_part2 as p14
from jobbrief.eval_analysis import stats
from jobbrief.eval_analysis.redact import file_sha256, file_size

for _fam in ("Malgun Gothic", "NanumGothic", "AppleGothic"):
    if any(f.name == _fam for f in font_manager.fontManager.ttflist):
        plt.rcParams["font.family"] = _fam
        break
plt.rcParams["axes.unicode_minus"] = False
plt.rcParams["axes.spines.top"] = False
plt.rcParams["axes.spines.right"] = False
plt.rcParams["figure.dpi"] = 110

EFFORT_COLOR = {"high": "#1f4e79", "medium": "#d97706", "low": "#6b7280"}
BLUE, GRAY, RED = "#1f4e79", "#6b7280", "#b91c1c"


def md(text: str) -> None:
    """마크다운 출력."""
    display(Markdown(text))


def table(headers: list[str], rows: list[list[object]]) -> str:
    """마크다운 표 문자열."""
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def pct(x: float) -> str:
    """비율을 퍼센트 문자열로."""
    return f"{x * 100:.1f}%"


def forest(ax, rates: list[an.Rate], *, color: str = BLUE) -> None:
    """비율과 Wilson 구간을 가로 점-막대로 그린다."""
    ys = list(range(len(rates)))[::-1]
    for y, r in zip(ys, rates, strict=True):
        ax.plot([r.lo, r.hi], [y, y], color=color, lw=2)
        ax.plot([r.p], [y], "o", color=color)
        ax.text(1.02, y, f"{r.k}/{r.n}", va="center", transform=ax.get_yaxis_transform())
    ax.set_yticks(ys, [r.label for r in rates])
    ax.set_xlim(0, 1)


# %% [markdown]
# ## 1. E2 재무 자연어 질의 — 정답률의 불확실성
#
# 시험용 30문항(동결) 1회차가 판정 기준이고, 같은 질문을 3회 반복했습니다.
# 유형별 표본이 4~8개라 구간이 매우 넓습니다. 이 30문항의 정답은 당시 **사람이 검증한 E1 4행(삼성전자 3개 연도와 IT 업종 1개사)** 에서만
# 나왔기 때문에 그 두 회사 질문에 한정된 결과입니다. 지금은 E1 12행이 모두 원문과 대조되어(사람 4행 + AI 대조 8행,
# 72/72 일치) 금융업·지주사 등을 덮는 확장 40문항을 따로 돌렸습니다(2부 11절).

# %%
by_type = an.e2_by_type()
reps = an.e2_repeat_accuracy()
fig, axes = plt.subplots(1, 2, figsize=(10, 3.2), gridspec_kw={"width_ratios": [3, 2]})
forest(axes[0], by_type)
axes[0].set_xlabel("정답률 (점: 관측, 선: Wilson 95%)")
axes[0].set_title("시험용 1회차, 유형별")
forest(axes[1], reps, color=GRAY)
axes[1].set_xlim(0.5, 1)
axes[1].set_xlabel("정답률")
axes[1].set_title("3회 반복 각각 (전체)")
fig.tight_layout()
plt.show()

total = next(r for r in by_type if r.label == "전체")
cost = an.e2_question_costs()
md(
    f"- 전체 **{total.k}/{total.n} = {pct(total.p)}**, Wilson 95% 구간 "
    f"{pct(total.lo)}–{pct(total.hi)}. 유형별로는 `year_compare` 5/6(오답 1개)만 100%가 아니고, "
    "나머지 유형은 모두 만점이지만 표본이 4~8개라 구간 하한은 0.5~0.7입니다.\n"
    f"- 3회 반복의 정답 수는 {', '.join(f'{r.k}/{r.n}' for r in reps)}로 같습니다"
    "(오답은 매번 같은 질문 t13).\n"
    f"- 질문 1건당 비용 중앙값 ${statistics.median(cost['cost']):.4f}, "
    f"지연 중앙값 {statistics.median(cost['seconds']):.2f}초, "
    f"p95 {sorted(cost['seconds'])[int(0.95 * len(cost['seconds']))]:.2f}초 "
    f"(3회 × 30문항 = {len(cost['cost'])}건)."
)

# %% [markdown]
# ## 2. effort — 비용·속도·품질의 관계
#
# `high`는 기본값, `medium`·`low`는 추론 토큰이 0이 되는 것이 1차 실험(posting_a 브리프, effort당 2회)에서
# 관찰됐습니다. 품질은 E4(근거성)와 E2(개발용 12문항)로만 쟀습니다. `low`의 품질은 측정하지 않았습니다.

# %%
rows = an.effort_table()
reg = an.call_time_regression()
fig, axes = plt.subplots(1, 3, figsize=(12, 3.4))
names = [r["effort"] for r in rows]
cols = [EFFORT_COLOR[n] for n in names]
axes[0].bar(names, [r["seconds"] for r in rows], color=cols)
axes[0].set_title("브리프 1건 시간(초, 회차 평균)")
axes[1].bar(names, [r["cost"] for r in rows], color=cols)
axes[1].set_title("브리프 1건 비용($, 회차 평균)")
for ax, key, fmt in ((axes[0], "seconds", "{:.1f}"), (axes[1], "cost", "{:.3f}")):
    for i, r in enumerate(rows):
        ax.text(i, r[key], fmt.format(r[key]), ha="center", va="bottom")
for eff in ("high", "medium", "low"):
    pts = [(x, y) for x, y, e in reg["points"] if e == eff]
    axes[2].scatter(*zip(*pts, strict=True), s=22, color=EFFORT_COLOR[eff], label=eff, alpha=0.85)
xs = [p[0] for p in reg["points"]]
xr = [0, max(xs)]
axes[2].plot(
    xr,
    [reg["intercept_seconds"] + reg["seconds_per_1k_tokens"] / 1000 * x for x in xr],
    "k--",
    lw=1,
)
axes[2].set_xlabel("호출 1건의 출력 토큰(추론 포함)")
axes[2].set_ylabel("호출 시간(초)")
axes[2].set_title(f"호출 시간은 토큰에 비례 (R²={reg['r2']:.2f})")
axes[2].legend(frameon=False)
fig.tight_layout()
plt.show()

e4 = {r.label: r for r in an.e4_partial_rates()}
base_e4, med_e4 = e4["기준선 v3·high (12-15)"], e4["effort medium (12-21)"]
dev = an.e2_effort_dev()
by_eff = {r["effort"]: r for r in rows}
quality = {
    "high": f"E4 부분 지지 {base_e4.k}/{base_e4.n} ({pct(base_e4.p)}), E2 개발용 "
    f"{int(dev['high']['correct'])}/{int(dev['high']['total'])}",
    "medium": f"E4 부분 지지 {med_e4.k}/{med_e4.n} ({pct(med_e4.p)}), E2 개발용 "
    f"{int(dev['medium']['correct'])}/{int(dev['medium']['total'])}",
    "low": "측정하지 않음",
}
md(
    table(
        ["effort", "시간(초)", "비용($)", "출력 토큰", "추론 토큰", "품질(측정한 것)"],
        [
            [
                r["effort"],
                f"{r['seconds']:.1f}",
                f"{r['cost']:.4f}",
                f"{r['output_tokens']:,.0f}",
                f"{r['thinking_tokens']:,.0f}",
                quality[r["effort"]],
            ]
            for r in rows
        ],
    )
)
md(
    f"- medium은 high보다 시간이 {pct(1 - by_eff['medium']['seconds'] / by_eff['high']['seconds'])}, "
    f"비용이 {pct(1 - by_eff['medium']['cost'] / by_eff['high']['cost'])} 적습니다(회차 {rows[0]['runs']}"
    "회 평균, 모두 posting_a 하나).\n"
    f"- 호출 시간은 출력 토큰에 거의 비례합니다: 1,000토큰당 약 **{reg['seconds_per_1k_tokens']:.1f}초**,"
    f" R²={reg['r2']:.2f}(호출 {reg['n']}건). medium·low의 시간 단축은 추론 토큰이 0이 되어 "
    "출력 토큰이 줄어든 것과 같은 방향입니다(effort를 바꾼 호출들을 섞은 회귀라 인과 증명은 아닙니다).\n"
    "- **품질은 두 평가가 엇갈립니다.** E2(숫자 질의)는 12/12 동률이었고, E4(근거성)는 medium에서 "
    f"부분 지지가 {base_e4.k}/{base_e4.n}에서 {med_e4.k}/{med_e4.n}로 늘었습니다"
    "(참고용 기준선과의 탐색적 비교, 아래 4절). "
    "E4 high는 반복이 없어 이 차이가 변동으로 설명되는지는 2부(R2)에서 가립니다."
)

# %% [markdown]
# ## 3. E8 속도 — 목표선(90초)과 변동
#
# 전체 경로 회차들의 시간입니다(콜드 포함, 짝수 개일 때 p50은 가운데 두 값의 평균 — 기록과 같은 정의).
# 구간은 중앙값의 부트스트랩 95% 구간입니다. 세 실행은 날짜·코드가 달라 서로 직접 비교할 수 없습니다.

# %%
perf = an.perf_summary()
fig, ax = plt.subplots(figsize=(8, 3.6))
for i, row in enumerate(perf):
    xs = [i + (j - (row["n"] - 1) / 2) * 0.05 for j in range(row["n"])]
    ax.scatter(xs, row["seconds"], color=BLUE, s=28, zorder=3)
    lo, hi = row["median_ci"]
    ax.fill_between([i - 0.3, i + 0.3], lo, hi, color=BLUE, alpha=0.15)
    ax.plot([i - 0.3, i + 0.3], [row["p50"]] * 2, color=BLUE, lw=2)
ax.axhline(90, color=RED, ls="--", lw=1)
ax.text(-0.45, 90.6, "목표 90초", color=RED, ha="left")
ax.set_xticks(range(len(perf)), [r["label"] for r in perf])
ax.set_ylabel("전체 경로 시간(초)")
ax.set_title("회차별 시간(점), p50(선), 중앙값 95% 구간(띠)")
fig.tight_layout()
plt.show()

md(
    table(
        ["실행", "회차", "p50", "중앙값 95% 구간", "평균", "범위", "회당 평균 비용"],
        [
            [
                r["label"],
                r["n"],
                f"{r['p50']:.1f}",
                f"{r['median_ci'][0]:.1f}–{r['median_ci'][1]:.1f}",
                f"{r['mean']:.1f}",
                f"{r['min']:.1f}–{r['max']:.1f}",
                f"${r['mean_cost']:.3f}",
            ]
            for r in perf
        ],
    )
)
inside = [r["label"] for r in perf if r["median_ci"][0] <= 90 <= r["median_ci"][1]]
above = [r["label"] for r in perf if r["median_ci"][0] > 90]
widths = ", ".join("{:.1f}초".format(r["median_ci"][1] - r["median_ci"][0]) for r in perf)
md(
    f"- 중앙값 구간이 90초를 포함하는 실행: {', '.join(inside) if inside else '없음'}. "
    f"구간 전체가 90초 위인 실행: {', '.join(above) if above else '없음'}. "
    f"구간 폭은 {widths}입니다. 8회 표본으로는 구간이 90초를 포함하는 실행에서 "
    "p50이 목표선 위인지 아래인지 가르기 어렵습니다.\n"
    "- 노드별 시간은 아래 표(뉴스 제거 후 실행)와 같고, 가장 긴 노드가 임계 경로를 정합니다."
)
nm = an.node_medians(an.PERF_FILES["뉴스 제거(12-17)"])
md(
    table(
        ["노드", "중앙값(초)"],
        [[k, f"{v:.1f}"] for k, v in sorted(nm.items(), key=lambda kv: -kv[1]) if v >= 0.5],
    )
)

# %% [markdown]
# ## 4. E4 근거성 — 부분 지지 비율은 실행·프롬프트 사이에서 얼마나 다른가
#
# 모든 실행의 judge는 같은 모델·프롬프트입니다. 기준선은 단일 실행이고, b·d·v6는 프롬프트를 바꾼 실행입니다
# (이후 되돌림). 구간은 Wilson 95%, 검정은 기준선과의 Fisher 양측입니다.
#
# **이 절의 p값은 모두 탐색적입니다.** 사전 등록(`EVALUATION.md` A)상 12-15 기준선은 저장소 히스토리가 합쳐져
# 있어 지금의 코드·프롬프트와 같은지 확인할 수 없으므로 **참고용**(주 분석 제외)입니다. 사전 등록 가설 R2·R3는
# 이 기준선이 아니라 새로 돌리는 high 반복 4회와 비교해 판정하며, 아래 p값은 그 판정에 쓰지 않습니다.

# %%
rates = an.e4_partial_rates()
vs = an.e4_vs_baseline()
fig, ax = plt.subplots(figsize=(8, 3.2))
forest(ax, rates)
ax.axvline(0.07, color=RED, ls="--", lw=1)
ax.text(0.072, len(rates) - 0.45, "목표선 7%", color=RED)
ax.set_xlim(0, 0.6)
ax.set_xlabel("부분 지지 항목 비율 (Wilson 95%)")
fig.tight_layout()
plt.show()

md(
    table(
        ["실행", "부분 지지", "비율", "95% 구간", "참고용 기준선 대비 Fisher 양측 p(탐색적)"],
        [
            [
                r.label,
                f"{r.k}/{r.n}",
                pct(r.p),
                f"{pct(r.lo)}–{pct(r.hi)}",
                "—" if i == 0 else f"{vs[i - 1]['p_two_sided']:.3f}",
            ]
            for i, r in enumerate(rates)
        ],
    )
)
md(
    "- (탐색적) 참고용 기준선(3/43)과 구별되는 것은 effort medium(13/44)뿐입니다. b 계열 세 실행은 모두 "
    'p > 0.2라 프롬프트 효과와 실행 변동을 가리지 못합니다(EVAL_LOG의 "분리 불가" 결론과 같습니다).\n'
    "- **한계**: 기준선은 단일 실행이고 날짜·코드가 다르며 사전 등록상 참고용입니다. medium이 변동 밖인지는 "
    "같은 조건 high를 반복해야 판정할 수 있습니다(사전 등록 R2, 2부)."
)
per = an.e4_by_company()
cos = sorted({c for v in per.values() for c in v})
md(
    "회사별 부분 지지 수 / 항목 수:\n\n"
    + table(
        ["실행", *cos],
        [[k, *[f"{v[c][0]}/{v[c][1]}" if c in v else "—" for c in cos]] for k, v in per.items()],
    )
)

# %% [markdown]
# ## 5. E6 갭 분석 — 일관성과 judge 점수
#
# 일관성은 `gap_consistency`와 같은 정의(쌍별 평균의 평균, 요건별 최빈 판정 비율)로 다시 계산해
# 기록값과 일치하는지 확인한 뒤, 쌍 안에서 요건을 복원추출해 구간을 냈습니다.
# 두 실행은 프롬프트(e 개선)와 날짜가 다르고 각각 1회라 **효과와 변동을 분리할 수 없습니다.**

# %%
sb = an.consistency_strata("2026-12-15_gap_consistency_outputs")
se = an.consistency_strata("2026-12-16_gap_consistency_outputs_e")
cb, ce = an.consistency_value(sb), an.consistency_value(se)
ci_b, ci_e = an.stratified_bootstrap_ci(sb), an.stratified_bootstrap_ci(se)

jb, je = (
    an.judge_item_means("2026-12-15_gap_judge"),
    an.judge_item_means("2026-12-16_gap_judge_e"),
)
jci_b, jci_e = stats.bootstrap_ci(jb), stats.bootstrap_ci(je)

fig, axes = plt.subplots(1, 3, figsize=(13, 3.4), gridspec_kw={"width_ratios": [1.1, 1.1, 2.2]})
for ax, vals, cis, title, xlim in (
    (axes[0], (cb, ce), (ci_b, ci_e), "판정 일관성(목표 0.9)", (0.8, 1.0)),
    (
        axes[1],
        (statistics.fmean(jb), statistics.fmean(je)),
        (jci_b, jci_e),
        "judge 평균(목표 4.0)",
        (3.6, 5.0),
    ),
):
    for y, (v, (lo, hi), c) in enumerate(zip(vals, cis, (GRAY, BLUE), strict=True)):
        ax.plot([lo, hi], [y, y], color=c, lw=2)
        ax.plot([v], [y], "o", color=c)
    ax.set_yticks([0, 1], ["기준선(12-15)", "e 적용(12-16)"])
    ax.set_xlim(*xlim)
    ax.set_title(title)
for ax in axes[:2]:
    ax.set_ylim(-0.6, 1.6)
jc_base = an.judge_score_counts("2026-12-15_gap_judge")
jc_e = an.judge_score_counts("2026-12-16_gap_judge_e")
labels = {
    "accuracy": "정확성",
    "evidence": "근거성",
    "actionability": "실행 가능성",
    "coverage": "누락 없음",
    "no_exaggeration": "과장 없음",
}
for k, ax_name in enumerate(an.GAP_AXES):
    for off, counts, c in ((-0.2, jc_base, GRAY), (0.2, jc_e, BLUE)):
        n_axis = sum(counts[ax_name].values())
        top, low = counts[ax_name].get(5, 0), sum(v for s, v in counts[ax_name].items() if s <= 3)
        axes[2].bar(k + off, top / n_axis, 0.38, color=c)
        axes[2].text(k + off, top / n_axis + 0.02, f"3점↓ {low}", ha="center", fontsize=8)
axes[2].set_ylim(0, 1.15)
axes[2].set_xticks(range(5), [labels[a] for a in an.GAP_AXES])
axes[2].set_title("축별 5점 비율(회색 기준선, 파랑 e), 막대 위: 3점 이하 개수(15개 중)")
fig.tight_layout()
plt.show()


def share_ge4(counts: dict) -> float:
    """모든 축·항목 점수 중 4점 이상 비율."""
    total = sum(v for c in counts.values() for v in c.values())
    return sum(v for c in counts.values() for s, v in c.items() if s >= 4) / total


hum = an.read("2026-12-15_gap_review")["metrics"]
hum_diffs = [v for k, v in hum.items() if k.startswith("judge_mean_abs_diff_")]
md(
    f"- 일관성 재계산: 기준선 {cb:.4f}(기록 0.9213), e {ce:.4f}(기록 0.9843). "
    f"구간은 {ci_b[0]:.3f}–{ci_b[1]:.3f} 대 {ci_e[0]:.3f}–{ci_e[1]:.3f}"
    f"{'로 겹치지 않습니다' if ci_e[0] > ci_b[1] else '로 겹칩니다'}. "
    "단 구간은 요건 표본(26개)의 변동만 반영하고, **같은 프롬프트의 실행 간 변동은 반영하지 않습니다.**\n"
    f"- judge 평균(항목 15개): 기준선 {statistics.fmean(jb):.3f} ({jci_b[0]:.2f}–{jci_b[1]:.2f}), "
    f"e {statistics.fmean(je):.3f} ({jci_e[0]:.2f}–{jci_e[1]:.2f}). "
    f"전체 축 점수 중 4점 이상이 기준선 {pct(share_ge4(jc_base))}, e {pct(share_ge4(jc_e))}라 "
    "천장에 가까워 변별력이 낮습니다.\n"
    f"- 사람 채점은 3개뿐이어서(축별 judge와의 평균 절대 차이 {min(hum_diffs):.2f}~"
    f"{max(hum_diffs):.2f}점) 상관·κ는 계산하지 않았습니다."
)

# %% [markdown]
# ## 6. E7 첨삭 — 표본이 작을 때의 구간
#
# 심은 흠 7개와 흠 없는 쌍 33개입니다. v2는 유형 정의를 바꾸고 같은 초안으로 다시 쟀습니다(N=1).

# %%
e7 = an.e7_rates()
fig, ax = plt.subplots(figsize=(7, 2.8))
forest(ax, e7)
ax.set_xlabel("비율 (Wilson 95%)")
fig.tight_layout()
plt.show()
md(
    table(
        ["항목", "개수", "비율", "95% 구간"],
        [[r.label, f"{r.k}/{r.n}", pct(r.p), f"{pct(r.lo)}–{pct(r.hi)}"] for r in e7],
    )
    + f"\n\n- 탐지는 v1 {pct(e7[0].lo)}–{pct(e7[0].hi)}, v2 {pct(e7[2].lo)}–{pct(e7[2].hi)}로 "
    "구간이 크게 겹쳐 v1과 v2의 탐지 차이는 표본으로 구별되지 않습니다. "
    f"오탐은 v1 {pct(e7[1].lo)}–{pct(e7[1].hi)}, v2 {pct(e7[3].lo)}–{pct(e7[3].hi)}로 "
    f"{'겹치지 않아' if e7[3].hi < e7[1].lo else '겹쳐'} 정의 변경의 영향을 읽을 수 있습니다"
    "(다만 같은 초안·정답표를 본 뒤의 재측정이라 독립 검증은 아닙니다)."
)

# %% [markdown]
# ---
# # Phase 14 — 2부: 사전 등록 판정 (반복 실행, 2026-12-22)
#
# 1부(위)는 이미 결과를 본 자료의 재분석이라 **탐색적**입니다. 2부의 7~11절은 결과를 보기 **전에**
# `docs/EVALUATION.md` "Phase 14 사전 등록"에 적어 둔 규칙(R1~R7, D, E2 확장 F-1의 T1~T6)을
# **문장 그대로** 적용한 판정이고, 12절만 사전 등록에 없던 **탐색 분석**입니다.
# 결과가 기대와 달라도 규칙대로 해석했습니다. 사전 등록에 R4는 없습니다(번호가 건너뛰어져 있고 내용이 없습니다).
#
# 새로 돌린 실행은 모두 커밋 `87b6277`(미커밋 변경 없음)에서 같은 코드·프롬프트로 실행했고,
# 재시도·실패·상한 도달은 없었습니다. 저장소의 파일은 사업보고서 원문 발췌 규칙(A)에 따라 변환한
# 것(`data/eval/results/phase14/`)이며, 이 절의 계산은 변환본만 읽습니다.

# %%
runs = p14.e4_new_runs()
summ = p14.summarize_runs(runs)
med_k, med_n = p14.medium_partial()
bd_k, bd_n, bd_parts = p14.prompt_series_pooled()
r1 = p14.r1_verdict(runs)
r2 = p14.r2_verdict(runs, (med_k, med_n))
r3 = p14.r3_verdict(runs, (bd_k, bd_n))
passes = p14.judge_passes()
rep = p14.judge_reproducibility(passes)
sheet = p14.read_human_sheet(Path("data/eval/phase14_flip_sheet_ids_2026-12-22.csv"))
human = p14.human_vs_judge(sheet, passes)
e6 = p14.e6_noise(p14.e6_passes())
e2x = p14.e2_ext()
em = e2x["metrics"]
n_h = len(human)
h_match = sum(bool(h["match"]) for h in human)

r5_text = p14.r5_verdict(rep)
r6_hit = p14.r6_verdict(rep)
r7_big = e6["range"] >= 0.10
kappa_txt = f"{rep['kappa_mean']:.3f}" if rep["kappa_mean"] is not None else "n/a"
pcounts = "·".join(str(r["partial"]) for r in runs)

md(
    "## 7. 사전 등록 판정 요약\n\n"
    + table(
        ["규칙", "사전 등록 문장(요약)", "관측", "판정(규칙대로)"],
        [
            [
                "R1",
                "실행별 부분 지지 ≤ floor(0.07×N)인 횟수 k. k=0 또는 4면 단일 실행 판정이 안정적, 1~3이면 판정 불가",
                f"부분 지지 {pcounts}개(허용 {'·'.join(str(r['allowed']) for r in runs)}), k = {r1['k']}/4",
                f"**{r1['direction']}로 안정적**(k={r1['k']}). 재정의 후보(3회 평균 strict ≥ 0.93)는 조건에 해당하지 않아 기록하지 않음",
            ],
            [
                "R2",
                "medium 비율 > 새 4회 최대 비율 AND Fisher 단측 p<0.05면 효과",
                f"medium {med_k}/{med_n}({pct(r2['medium_rate'])}) vs 새 4회 최대 {pct(r2['max_new_rate'])}"
                f" ({'큼' if r2['above_max'] else '크지 않음'}), 새 4회 풀링 {r2['pooled'][0]}/{r2['pooled'][1]}"
                f", 단측 p = {r2['p_one_sided']:.3f}",
                "**효과로 볼 수 없음 → 분리 불가 유지**" if not r2["effect"] else "**효과**",
            ],
            [
                "R3",
                "b·d 14/108 vs 새 4회 풀링, Fisher 양측 p<0.05면 프롬프트 효과",
                f"b·d {bd_k}/{bd_n}({pct(r3['bd_rate'])}) vs {r3['pooled'][0]}/{r3['pooled'][1]}"
                f"({pct(r3['pooled_rate'])}), 양측 p = {r3['p_two_sided']:.3f}",
                "**분리 불가 유지**" if not r3["effect"] else "**프롬프트 효과**",
            ],
            [
                "R5",
                "항목 strict 라벨 κ ≥ 0.6이면 judge 재현성 보통 이상",
                f"3 pass 쌍별 κ 평균 {kappa_txt}, 일치율 {pct(rep['agreement_mean'])}, 뒤집힌 항목 {rep['flipped_strict']}개",
                f"**{r5_text}**",
            ],
            [
                "R6",
                "pass 간 부분 지지 개수 범위 ≥ 2면 judge 노이즈만으로 목표선 판정이 바뀔 수 있음",
                f"pass별 부분 지지 {'·'.join(str(x) for x in rep['partial_per_pass'])}, 범위 {rep['partial_range']}",
                "**해당(범위 ≥ 2)**" if r6_hit else "**해당하지 않음(범위 < 2)**",
            ],
            [
                "R7",
                "E6 4 pass 평균의 (최대−최소) ≥ 0.10이면 허용폭 −0.1은 judge 노이즈만으로 넘을 수 있는 크기",
                f"mean_overall {', '.join(f'{x:.3f}' for x in e6['overall'])}, 범위 {e6['range']:.3f}",
                "**허용폭만큼 큰 노이즈**"
                if r7_big
                else "**judge 노이즈는 허용폭보다 작다(생성 변동은 재지 않음)**",
            ],
            [
                "D",
                "뒤집힌 항목의 사람 판정 vs judge 3 pass 다수결(n<10이면 개수만)",
                f"뒤집힌 항목 {n_h}개 중 다수결과 같음 {h_match}개",
                f"**{h_match}/{n_h}** (임계 없는 기술 통계, 비율 없음)",
            ],
            [
                "T1~T6",
                "E2 확장 사전 목표(F-1)",
                f"{em['correct']}/{em['total']}, 함정 {em['absent_correct']}/{em['absent_total']}, "
                f"답할 수 없음 {em['unanswerable_correct']}/{em['unanswerable_total']}",
                "**6개 모두 달성**(11절)",
            ],
        ],
    )
)

# %% [markdown]
# ## 8. E4 근거성 반복 (R1·R2·R3)
#
# 같은 코드·프롬프트·effort high로 4개사(삼성전자·이마트·현대자동차·신한지주)의 생성과 judge를 새로 4번 돌렸습니다.
# **검정력 한계(사전 등록)**: 사전 등록은 새 4회의 부분 지지 비율을 7% 안팎으로 가정해 구간이 ±4%p 정도라 medium(약 30%)은
# 가려낼 수 있다고 적었습니다. 실제 새 4회 비율은 그보다 높아(아래) 구간이 ±6%p로 넓어졌고, medium과의 차이는 가려지지 않았습니다.
# b 계열(약 13%)처럼 작은 차이는 애초에 가려내기 어렵다고 적은 대로입니다.

# %%
fig, axes = plt.subplots(1, 2, figsize=(11, 3.6), gridspec_kw={"width_ratios": [1, 1.5]})
ax = axes[0]
ax.bar(
    [f"새 {r['run']}회" for r in runs],
    [r["partial"] for r in runs],
    color=BLUE,
)
for i, r in enumerate(runs):
    ax.text(i, r["partial"] + 0.15, f"{r['partial']}/{r['n']}", ha="center")
ax.axhline(3, color=RED, ls="--", lw=1, label="허용 3개")
ax.legend(frameon=False, loc="upper right")
ax.set_ylim(0, 13)
ax.set_ylabel("부분 지지 개수")
ax.set_title("실행별 부분 지지(R1)")
ax = axes[1]
base_k, base_n = e4["기준선 v3·high (12-15)"].k, e4["기준선 v3·high (12-15)"].n
rows_f = [
    *[an.rate(f"새 high {r['run']}회", r["partial"], r["n"]) for r in runs],
    an.rate("새 4회 풀링", summ["pooled_partial"], summ["pooled_n"]),
    an.rate("effort medium (12-21)", med_k, med_n),
    an.rate("b·d 3개 실행 풀링", bd_k, bd_n),
    an.rate("참고용 기준선 (12-15)", base_k, base_n),
]
forest(ax, rows_f)
ax.axvline(0.07, color=RED, ls="--", lw=1)
ax.set_xlim(0, 0.6)
ax.set_xlabel("부분 지지 항목 비율 (Wilson 95%)")
ax.set_title("비율 비교(R2·R3, 기준선은 참고용)")
fig.tight_layout()
plt.show()

md(
    table(
        ["실행", "항목", "supported", "부분 지지", "미지지", "strict", "허용 개수", "비용"],
        [
            [
                f"새 {r['run']}회",
                r["n"],
                r["supported"],
                r["partial"],
                r["unsupported"],
                pct(r["strict"]),
                r["allowed"],
                f"${r['cost']:.3f}",
            ]
            for r in runs
        ]
        + [
            [
                "**풀링**",
                summ["pooled_n"],
                summ["pooled_supported"],
                summ["pooled_partial"],
                summ["pooled_unsupported"],
                f"{pct(summ['pooled_supported'] / summ['pooled_n'])} "
                f"({pct(summ['pooled_strict_ci'][0])}–{pct(summ['pooled_strict_ci'][1])})",
                "",
                f"${sum(r['cost'] for r in runs):.3f}",
            ]
        ],
    )
)
sd_p = summ["partial_sd"]
md(
    f"- **보고 지표**: strict 비율은 평균 {pct(summ['strict_mean'])}, 표준편차 {pct(summ['strict_sd'])}p, "
    f"범위 {pct(summ['strict_range'][0])}–{pct(summ['strict_range'][1])}. 부분 지지 개수는 평균 "
    f"{summ['partial_mean']:.2f}, 표준편차 {sd_p:.2f}, 범위 {summ['partial_range'][0]}–{summ['partial_range'][1]}. "
    f"풀링 부분 지지 비율은 {summ['pooled_partial']}/{summ['pooled_n']} = "
    f"{pct(summ['pooled_partial'] / summ['pooled_n'])}(Wilson 95% "
    f"{pct(summ['pooled_partial_ci'][0])}–{pct(summ['pooled_partial_ci'][1])}). 미지지 항목은 모든 실행에서 0개입니다(관대한 "
    "기준 `citation_accuracy`는 4회 모두 1.000).\n"
    f"- **R1**: 4회 모두 부분 지지가 허용 개수(3개)를 넘었습니다(k={r1['k']}). 규칙대로 k=0은 "
    '**"단일 실행 판정이 안정적"**이며 방향은 **미달**입니다. 즉 현재 코드·프롬프트·high 조건에서 strict 목표선 '
    "0.93은 4번 중 한 번도 넘지 못했습니다(strict 최대 "
    f'{pct(summ["strict_range"][1])}). k가 1~3이 아니므로 "3회 반복 평균 strict ≥ 0.93"으로 목표를 재정의하는 '
    "안(ROADMAP 후보)은 조건에 해당하지 않습니다. 사전 등록상 참고용인 12-15 기준선(3/43, strict 40/43)은 새 4회와 "
    "같은 조건이라는 근거가 없어 이 판정에 쓰지 않았고, 새 4회의 어느 실행도 그 수준에 이르지 못했다는 것만 "
    "참고로 적습니다.\n"
    f"- **R2**: medium {med_k}/{med_n}({pct(r2['medium_rate'])})는 새 4회의 최대 비율({pct(r2['max_new_rate'])})보다 "
    f"크지만, 새 4회 풀링({pct(r3['pooled_rate'])})에 대한 Fisher 단측 p = {r2['p_one_sided']:.3f}로 0.05를 넘습니다. "
    '두 조건(최대 비율 초과 AND p<0.05) 중 하나가 충족되지 않아 **"medium 탈락은 효과"라고 볼 수 없고 '
    '"분리 불가"를 유지**합니다. 1부의 참고용 기준선 대비 p=0.011은 기준선이 낮은 값이었기 때문에 나온 '
    "탐색적 결과였고, 같은 조건으로 새로 돌린 high와 비교하면 사라집니다. 다른 날 실행이라는 단서가 붙습니다.\n"
    f"- **R3**: b·d 계열 풀링 {bd_k}/{bd_n}({pct(r3['bd_rate'])})와 새 4회 풀링 "
    f"{r3['pooled'][0]}/{r3['pooled'][1]}({pct(r3['pooled_rate'])})의 Fisher 양측 p = {r3['p_two_sided']:.3f}로 "
    '0.05를 넘어 **"분리 불가 유지"**입니다. 과거 b·d 되돌림 판정은 바꾸지 않습니다.'
)

# %% [markdown]
# ## 9. judge 재현성과 사람 판정 (R5·R6·D)
#
# 새 1회차의 생성 결과(44개 항목)를 judge가 3번(원래 채점 + 추가 2번) 채점했습니다. 같은 모델·프롬프트·effort high이고
# 인용 청크는 색인에서 청크 ID로 다시 읽어 생성 때와 같은 전문을 줬습니다.

# %%
fig, axes = plt.subplots(1, 2, figsize=(9, 3.2))
ax = axes[0]
ax.bar(["pass 1(원판정)", "pass 2", "pass 3"], rep["partial_per_pass"], color=GRAY)
for i, v in enumerate(rep["partial_per_pass"]):
    ax.text(i, v + 0.15, str(v), ha="center")
ax.set_ylabel("부분 지지 개수")
ax.set_ylim(0, 12)
ax.set_title("같은 생성 결과의 judge 3 pass")
ax = axes[1]
ax.bar([f"새 {r['run']}회" for r in runs], [r["partial"] for r in runs], color=BLUE)
for i, r in enumerate(runs):
    ax.text(i, r["partial"] + 0.15, str(r["partial"]), ha="center")
ax.set_ylim(0, 12)
ax.set_title("서로 다른 생성 4회의 judge 1 pass")
fig.tight_layout()
plt.show()

cl = rep["claims"]
md(
    table(
        ["쌍", "항목 strict 라벨 일치율", "κ"],
        [
            [
                x["pair"],
                pct(x["agreement"]),
                f"{x['kappa']:.3f}" if x["kappa"] is not None else "n/a",
            ]
            for x in rep["pairs"]
        ]
        + [["**평균**", f"**{pct(rep['agreement_mean'])}**", f"**{kappa_txt}**"]],
    )
)
md(
    f"- **R5**: 항목 strict 라벨(supported 대 그 외) κ 평균 **{kappa_txt}** ≥ 0.6이라 규칙대로 "
    f'**"{r5_text}"**입니다. 일치율 {pct(rep["agreement_mean"])}({rep["n"]}개 중 뒤집힌 항목 '
    f"**{rep['flipped_strict']}개**)를 함께 적습니다(부분 지지가 {min(rep['partial_per_pass'])}~"
    f"{max(rep['partial_per_pass'])}개로 드물어 κ는 불안정할 수 있습니다). 3분류(supported·partial·unsupported)로 "
    f"봐도 일치율 {pct(rep['verdict3_agreement_mean'])}, 뒤집힌 항목 {rep['flipped_verdict3']}개로 같습니다 "
    "(미지지가 한 번도 나오지 않아 strict 라벨과 같은 정보입니다).\n"
    f"- **R6**: pass별 부분 지지 개수는 {', '.join(str(x) for x in rep['partial_per_pass'])}로 범위 "
    f'{rep["partial_range"]}입니다. 2 미만이라 **"judge 노이즈만으로 목표선 판정이 바뀔 수 있다"는 문장은 쓰지 않습니다**'
    "(참고: 허용 개수 3개와 실제 개수 7~8개 사이 간격이 4~5개입니다).\n"
    f"- **주장 단위 일치**(사전 등록에 정의가 없어 분석 때 정함): 주장 분해는 pass마다 달라 문장으로 짝지을 수 없어, "
    f"① 세 pass의 주장 개수가 같은 항목 {cl['same_claim_count_items']}/{cl['items']}개에서 위치별 판정 쌍별 "
    f"일치율 {pct(cl['position_agreement'])}({cl['position_pairs']}쌍), ② 첫 주장(항목 제목이 말하는 핵심 주장) "
    f"판정 쌍별 일치율 {pct(cl['first_claim_agreement'])}, ③ pass별 주장 수 "
    f"{', '.join(str(x) for x in cl['claims_per_pass'])}개 중 supported "
    f"{', '.join(str(x) for x in cl['supported_claims_per_pass'])}개."
)
md(
    "**D. 뒤집힌 항목의 사람 판정**(사용자 1명, judge 판정을 가린 시트). 뒤집힘의 정의는 항목 strict 라벨이 3 pass에서 "
    "같지 않은 것이며, 시트를 만들기 전(4-0 구현 메모)에 이 정의로 정했습니다. 3분류로 정의해도 같은 2개입니다.\n\n"
    + table(
        ["항목", "회사", "judge 3 pass", "judge 다수결", "사람", "일치", "사람 메모"],
        [
            [
                h["sheet_id"],
                h["corp"],
                ", ".join(v.replace("partially_supported", "partial") for v in h["judge_votes"]),
                h["majority"],
                h["human"],
                "예" if h["match"] else "아니오",
                next(s["human_note"] for s in sheet if s["sheet_id"] == h["sheet_id"]),
            ]
            for h in human
        ],
    )
    + f"\n\n- 뒤집힌 항목이 {n_h}개(10개 미만)라 사전 등록대로 **비율은 쓰지 않고 개수만** 보고합니다: "
    f"사람 판정이 judge 다수결과 같은 항목 **{h_match}/{n_h}**. 두 항목 모두 judge 3 pass 중 2번은 supported, "
    "1번은 partial이었는데 사람은 둘 다 partial로 봤습니다. 사람 메모는 h01이 출처 귀속 문제(외부 조사기관 전망을 "
    "회사 전망으로 표현), h02가 제목의 범위 확대(원문에서 AI는 일부 영역)로, 둘 다 항목 문장이 청크에 있는 "
    "내용보다 넓거나 다르게 쓰인 경우입니다.\n"
    "- **한계**: 뒤집힌 항목만 본 것이라 judge 전체 정확도로 일반화할 수 없고(안 뒤집힌 42개는 사람이 보지 않았습니다), "
    '사람은 1명입니다. 이 결과는 "judge가 다수결에서 놓친 부분 지지 항목이 있을 수 있다"는 사례 2건일 뿐 '
    "judge가 관대하다는 증거가 아닙니다."
)

# %% [markdown]
# ## 10. E6 judge 노이즈 (R7)
#
# 12-16 e 실행의 저장 출력 15개를 judge가 3번 더 채점했습니다(원판정 포함 4 pass, 같은 모델·프롬프트·루브릭).
# 생성은 다시 하지 않아 **생성 변동은 이번에 재지 않았습니다.**

# %%
fig, axes = plt.subplots(1, 2, figsize=(11, 3.4), gridspec_kw={"width_ratios": [1, 1.4]})
ax = axes[0]
labels4 = ["원판정(12-16)", "추가 1", "추가 2", "추가 3"]
ax.plot(labels4, e6["overall"], "o-", color=BLUE)
mid = (max(e6["overall"]) + min(e6["overall"])) / 2
ax.fill_between(
    range(4), mid - 0.05, mid + 0.05, color=RED, alpha=0.12, label="허용폭 0.10(띠의 폭)"
)
for i, v in enumerate(e6["overall"]):
    ax.text(i, v + 0.008, f"{v:.3f}", ha="center")
ax.legend(frameon=False, loc="lower right")
ax.set_ylim(4.3, 4.5)
ax.set_ylabel("mean_overall")
ax.set_title(f"4 pass 평균, 범위 {e6['range']:.3f}")
ax = axes[1]
names_ax = [labels[a] for a in an.GAP_AXES]
ax.bar(names_ax, [e6["axis_kappa"][a] for a in an.GAP_AXES], color=GRAY)
for i, a in enumerate(an.GAP_AXES):
    ax.text(i, e6["axis_kappa"][a] + 0.02, f"{e6['axis_kappa'][a]:.2f}", ha="center")
ax.axhline(0.6, color=RED, ls="--", lw=1)
ax.set_ylim(0, 1)
ax.set_title("축별 quadratic-weighted κ(6쌍 평균)")
fig.tight_layout()
plt.show()

md(
    table(
        ["축", "pass별 평균(원·1·2·3)", "항목별 pass 간 SD 평균", "κ(6쌍 평균)"],
        [
            [
                labels[a],
                " · ".join(f"{x:.3f}" for x in e6["axis_means"][a]),
                f"{e6['axis_sd'][a]:.3f}",
                f"{e6['axis_kappa'][a]:.2f}" if e6["axis_kappa"][a] is not None else "n/a",
            ]
            for a in an.GAP_AXES
        ],
    )
)
md(
    f"- **R7**: 4 pass `mean_overall`은 {', '.join(f'{x:.3f}' for x in e6['overall'])}이고 (최대−최소) = "
    f'**{e6["range"]:.3f}** < 0.10이라 규칙대로 **"judge 노이즈는 허용폭(−0.1)보다 작다(생성 변동은 이번에 재지 않았다)"**입니다. '
    f"다만 범위가 허용폭의 {e6['range'] / 0.10 * 100:.0f}% 수준이고 4 pass뿐이며, 원판정(4.453)이 4 pass 중 가장 높습니다.\n"
    f"- 평균은 안정적이지만 **개별 점수는 흔들립니다**: 항목별 5축 평균의 pass 간 SD는 평균 {e6['item_sd_mean']:.3f}, "
    f"최대 {e6['item_sd_max']:.3f}이고, 축별 κ는 실행 가능성 {e6['axis_kappa']['actionability']:.2f}부터 "
    f"누락 없음 {e6['axis_kappa']['coverage']:.2f}·근거성 {e6['axis_kappa']['evidence']:.2f}까지 낮습니다"
    "(4~5점에 몰린 천장 효과로 κ가 낮게 나오는 면도 있습니다). 축별 점수 1개로 개선·악화를 말하면 안 됩니다.\n"
    "- **범위 밖(사전 등록)**: 일관성 0.921→0.984와 judge 평균 4.267→4.453이 개선 효과인지 실행 변동인지는 "
    "**이번에도 분리할 수 없습니다.** judge 노이즈가 작다는 것은 그 차이가 판정 노이즈만의 결과가 아님을 말할 뿐, "
    "생성 반복 없이는 효과와 생성 변동을 가를 수 없습니다."
)

# %% [markdown]
# ## 11. E2 재무 질의 확장 시험셋 (F-1의 T1~T6)
#
# 40문항(단일 14·매출 없음 함정 5·회사 비교 8·비율 8·답할 수 없음 5)을 effort medium으로 3번 돌렸습니다.
# 정답은 E1의 12행(사람 검증 4행 + AI가 DART 원문과 대조한 8행)에서만 나옵니다. 1부 1절의 시험용 30문항은
# 정답이 **사람 검증 4행(삼성전자와 IT 업종 1개사)** 에서만 나오는 질문이었고, 이 확장이 금융업·지주사·
# 그 밖의 회사를 처음 덮습니다(단, 8행은 사람이 아니라 AI 대조 값이 정답입니다).

# %%
type_rates = [an.rate(t, k, n) for t, (k, n) in e2x["by_type"].items()]
sector_rates = [an.rate(t, k, n) for t, (k, n) in e2x["by_sector"].items()]
fig, axes = plt.subplots(1, 2, figsize=(10, 3.0))
forest(axes[0], type_rates)
axes[0].set_xlim(0.4, 1)
axes[0].set_title("유형별(1회차)")
forest(axes[1], sector_rates)
axes[1].set_xlim(0.4, 1)
axes[1].set_title("업종별(1회차)")
for a in axes:
    a.set_xlabel("정답률 (Wilson 95%)")
fig.tight_layout()
plt.show()
t_all = e2x["all"]
md(
    table(
        ["#", "지표", "목표", "관측", "달성"],
        [
            ["T1", "전체 정답률(1회차)", "≥ 85% (34/40)", f"{em['correct']}/{em['total']}", "예"],
            [
                "T2",
                "답할 수 없는 5문항",
                "5/5",
                f"{em['unanswerable_correct']}/{em['unanswerable_total']}",
                "예",
            ],
            [
                "T3",
                "매출 없음 함정 정답",
                "≥ 4/5",
                f"{em['absent_correct']}/{em['absent_total']}",
                "예",
            ],
            [
                "T4",
                "함정에서 숫자 표시(3회 전체)",
                "0건",
                f"{em['absent_numbers_shown_all_runs']}건",
                "예",
            ],
            [
                "T5",
                "SQL 실행 오류율",
                "≤ 5%",
                f"{em['sql_errors']}/{em['sql_attempts']} = {pct(em['sql_error_rate'])}",
                "예",
            ],
            ["T6", "숫자 환각(3회 전체)", "0건", f"{em['hallucinated_numbers_all_runs']}건", "예"],
            ["참고", "3회 반복 일치율", "≥ 90%(판정 아님)", pct(e2x["repeat_agreement"]), "—"],
        ],
    )
)
md(
    f"- **T1~T6 모두 달성**했습니다. 전체 {t_all.k}/{t_all.n}, Wilson 95% 구간 {pct(t_all.lo)}–{pct(t_all.hi)}"
    f"(3회 반복 정답 수 {', '.join(str(x) for x in e2x['run_correct'])}). 40문항이라 만점의 구간 하한은 "
    f'{pct(t_all.lo)}이며, 목표 85%의 점추정 기준(T1)은 충족하지만 "참 정확도가 85%를 넘는다"까지는 말할 수 없습니다.\n'
    f"- 금융업 질문 {e2x['by_sector']['금융업'][1]}개, 비금융 {e2x['by_sector']['비금융'][1]}개, 정답 셀이 없는 질문"
    f'(답할 수 없음) {e2x["by_sector"]["회사 없음"][1]}개 모두 만점입니다. **금융업 "매출 없음" 함정 5개를 전부 맞혔고**(숫자 표시 0건), '
    "카카오 질문은 값만 채점했습니다(대체 표시 여부는 채점하지 않음, 사전 등록).\n"
    f"- 호출당 평균 {e2x['seconds_mean']:.2f}초, 이 실행의 비용 ${e2x['cost']:.4f}(120호출).\n"
    "- **해석 한계**: 만점이라 이 시험셋은 변별력이 낮습니다(천장). 질문은 이 프로젝트 안에서 만들었고, 정답은 E1 행의 값이며 "
    '그중 8행은 AI가 원문과 대조한 값입니다. 모호한 질문은 사전 등록대로 제외해서 "모호한 질문에서의 동작"은 여전히 '
    "측정하지 않았습니다. 한 번(3회 반복)의 결과입니다."
)

# %% [markdown]
# ## 12. 탐색 분석 (사전 등록 없음)
#
# 이 절은 결과를 본 뒤에 질문을 정했으므로 **탐색적**입니다. 임계도 없고 위의 판정에 쓰지 않습니다.

# %%
base_ref = e4["기준선 v3·high (12-15)"]
p_ref = stats.fisher_exact(
    base_ref.k,
    base_ref.n - base_ref.k,
    summ["pooled_partial"],
    summ["pooled_n"] - summ["pooled_partial"],
)
pp = summ["pooled_partial"] / summ["pooled_n"]
binom_sd = statistics.fmean([(r["n"] * pp * (1 - pp)) ** 0.5 for r in runs])
cos4 = ["삼성전자", "이마트", "현대자동차", "신한지주"]
comp_rows = []
for c in cos4:
    ks = [r["per_company"].get(c, (0, 0)) for r in runs]
    comp_rows.append(
        [
            c,
            *[f"{k}/{n}" for k, n in ks],
            f"{sum(k for k, _ in ks)}/{sum(n for _, n in ks)}",
        ]
    )
rejudge_cost = sum(
    an.read(f"phase14/{p14.DAY}_e4_rejudge{i}_result")["config"]["cost_usd"] for i in (2, 3)
)
e6_cost = sum(c for c in e6["costs"] if c)
e4_cost = sum(r["cost"] for r in runs)
md(
    "**(a) 회사별 부분 지지 수 / 항목 수**\n\n"
    + table(["회사", "새 1회", "새 2회", "새 3회", "새 4회", "합계"], comp_rows)
    + "\n\n- 이마트가 4회 모두 가장 많거나 비슷하게 많고(합계 "
    f"{comp_rows[1][-1]}) 현대자동차는 거의 없습니다({comp_rows[2][-1]}). 한 실행의 strict 변동에는 "
    "이마트 한 곳의 변동이 크게 들어 있는 것으로 보입니다(4개사 4회라 확정은 못 합니다)."
)
md(
    "**(b) 실행 간 변동의 크기** — 새 4회의 부분 지지 개수 표준편차는 "
    f"{summ['partial_sd']:.2f}개이고, 항목이 서로 독립이고 풀링 비율 {pct(pp)}라고 가정한 이항분포의 표준편차는 약 "
    f'{binom_sd:.2f}개입니다. 관측된 변동이 "항목마다 독립적으로 부분 지지가 될 확률"로 설명되는 크기와 비슷해서, '
    "실행 사이의 추가적인 체계적 변동은 이 표본으로는 드러나지 않습니다. "
    "항목은 독립이 아니므로 대략적인 비교입니다.\n\n"
    "**(c) 생성 변동 대 judge 변동** — 같은 생성 결과를 judge가 3번 채점했을 때 부분 지지 개수의 범위는 "
    f"{rep['partial_range']}개(9절)인데, 서로 다른 생성 4회는 {summ['partial_range'][0]}~{summ['partial_range'][1]}개"
    f"(범위 {summ['partial_range'][1] - summ['partial_range'][0]}개)입니다. strict 지표의 실행 간 변동은 judge 노이즈보다 "
    "**생성 쪽 변동**이 훨씬 큰 몫으로 보입니다(비교 대상이 서로 다른 실행들이라 정식 분산 분해는 아닙니다).\n\n"
    "**(d) 참고용 기준선과의 거리** — 참고용 12-15 기준선 3/43과 새 4회 풀링 "
    f"{summ['pooled_partial']}/{summ['pooled_n']}의 Fisher 양측 p = {p_ref:.4f}입니다. 같은 조건이라는 근거가 없어 "
    '판정에는 쓰지 않지만(A), 이 간격은 "기준선의 통과"가 변동 범위의 가장 좋은 쪽이었거나 코드·프롬프트·색인이 '
    "그때와 달랐을 가능성을 모두 열어 둡니다. 어느 쪽인지는 가를 수 없습니다.\n\n"
    "**(e) 총 비용** — Phase 14 유료 실행의 합계는 "
    f"${e4_cost + rejudge_cost + e6_cost + e2x['cost']:.2f}(E4 새 4회 ${e4_cost:.2f}, E4 judge만 2회 "
    f"${rejudge_cost:.2f}, E6 judge만 3회 ${e6_cost:.2f}, E2 확장 ${e2x['cost']:.2f})로 상한 $11, 예상 $9.2 이내입니다."
)

# %% [markdown]
# ## 13. 한계와 이 자료로 알 수 없는 것
#
# | 질문 | 이번 결과 | 남은 한계 |
# |---|---|---|
# | strict 목표선(0.93)에서 단일 실행 판정이 안정적인가 | 현재 조건에서 4회 모두 미달(R1, k=0) | 4개사·항목 약 44개, 회사·프롬프트가 바뀌면 다름 |
# | medium 부분 지지가 변동 밖인가 | 분리 불가 유지(R2, p=0.094) | 다른 날 실행, 검정력 낮음 |
# | b·d 프롬프트 효과 | 분리 불가 유지(R3, p=0.25) | 검정력 낮음 |
# | judge 재현성 | 항목 라벨 κ 0.90, 부분 지지 개수 범위 1(R5·R6) | 한 생성 결과(44개), 같은 모델 채점 |
# | judge가 맞는가 | 뒤집힌 2개 모두 사람이 judge 다수결과 다름 | 사람 1명, 뒤집힌 항목만, n=2 |
# | E6 judge 평균 노이즈 | 4 pass 범위 0.08 < 0.10(R7) | 생성 변동은 재지 않음, 효과·변동 분리 불가 유지 |
# | 재무 질의가 금융업·지주사에서도 맞는가 | 확장 40문항 만점(T1~T6 달성) | 천장, 모호한 질문 제외, 정답 중 8행은 AI 대조 |
# | 다중비교 | 보정하지 않음(사전 등록) | 단측·양측 검정 R2·R3 두 개를 개별 α=0.05로 판정 |

# %% [markdown]
# ## 부록. 입력 파일과 해시
#
# 이 노트북이 읽은 결과 파일의 SHA-256 앞 12자리와 바이트 수입니다. 줄바꿈을 LF로 정규화한 내용 기준이라
# Windows(CRLF)·Linux에서 같습니다. 파일이 바뀌면 이 표가 달라집니다.

# %%
used = sorted(
    {
        "2026-12-21_finance_qa_test_medium_outputs",
        "2026-12-21_finance_qa_dev_high_r1",
        "2026-12-21_finance_qa_dev_medium_r1",
        "2026-12-21_effort_probe",
        *an.PERF_FILES.values(),
        *an.E4_FILES.values(),
        *(n.replace("groundedness", "groundedness_items", 1) for n in an.E4_FILES.values()),
        "2026-12-15_gap_consistency_outputs",
        "2026-12-16_gap_consistency_outputs_e",
        "2026-12-15_gap_judge",
        "2026-12-16_gap_judge_e",
        "2026-12-15_gap_review",
        "2026-12-15_review_judge",
        "2026-12-16_review_judge_v2",
        "2026-12-22_finance_qa_ext_medium",
        "2026-12-22_finance_qa_ext_medium_outputs",
        *(f"phase14/{p14.DAY}_e4_new{i}_{k}" for i in range(1, 5) for k in ("result", "items")),
        *(f"phase14/{p14.DAY}_e4_rejudge{i}_{k}" for i in (2, 3) for k in ("result", "items")),
        *(f"phase14/{p14.DAY}_e6_judge{i}_result" for i in (2, 3, 4)),
        f"phase14/{p14.DAY}_phase14_collect_redaction",
    }
)
extra_inputs = [
    Path("data/eval/phase14_flip_sheet_ids_2026-12-22.csv"),
    Path("data/eval/finance_qa_ext.jsonl"),
]
md(
    table(
        ["파일", "SHA-256(앞 12자리)", "바이트"],
        [
            [
                f"{n}.json",
                file_sha256(an.RESULTS / f"{n}.json")[:12],
                file_size(an.RESULTS / f"{n}.json"),
            ]
            for n in used
        ]
        + [[str(f).replace("\\", "/"), file_sha256(f)[:12], file_size(f)] for f in extra_inputs],
    )
    + "\n\nE4 새 실행의 항목 파일(`*_items.json`)은 발췌 규칙(A)에 따라 변환한 것이라 AI 문장이 일부 줄어 있을 수 있고, "
    "판정(verdict)과 청크 ID는 원본과 같습니다. 변환 전후 해시는 `phase14/2026-12-22_phase14_collect_redaction.json`에 있습니다."
)
