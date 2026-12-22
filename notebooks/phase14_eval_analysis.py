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

import matplotlib.pyplot as plt
from IPython.display import Markdown, display
from matplotlib import font_manager

from jobbrief.eval_analysis import analyses as an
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
# 유형별 표본이 4~8개라 구간이 매우 넓습니다.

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
# ## 7. 이 자료로 알 수 없는 것 → 2부(반복 실행)로 넘기는 질문
#
# | 질문 | 왜 지금 자료로 못 푸는가 | 2부의 방법(사전 등록) |
# |---|---|---|
# | E4 strict 목표선(0.93)에서 단일 실행 판정이 안정적인가 | 현재 프롬프트·high의 실행이 1회뿐 | R1: high 새 4회 |
# | medium의 부분 지지 13/44가 변동 밖인가 | 같은 조건 high 반복 없음 | R2 |
# | b 계열 프롬프트 효과 | 기준선 반복 없음, 검정력 부족 | R3 |
# | judge의 재현성(κ), 뒤집히는 항목 | judge를 같은 출력에 반복한 적 없음 | R5, R6, 사람 판정(D) |
# | E6 judge 평균의 노이즈 크기 | judge 1회, 허용폭 −0.1의 근거 없음 | R7 |
# | judge–사람 일치도 | 사람 채점 3~15개, 독립 12개는 전부 supported | 뒤집힌 항목의 사람 판정(D) |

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
    }
)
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
        ],
    )
)
