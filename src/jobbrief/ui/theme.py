"""신문 컨셉의 색 토큰과 CSS. 테마(config.toml)로 안 되는 것만 여기서 덧입힌다."""

from __future__ import annotations

PAPER = "#F8F4EA"  # 지면
BACKDROP = "#EFE9DC"  # 지면 바깥
INK = "#1C1A17"
SUB = "#4A453D"
MUTED = "#5A544A"
ACCENT = "#7A1C1C"  # 포인트 색은 적갈색 하나
RULE = "#CFC6B3"  # 구분선(장식)
BOX = "#FBF8F1"  # 상자·코드의 옅은 미색 바탕
TEXT_COLORS = (INK, SUB, MUTED, ACCENT)  # 글자에 쓰는 색(대비 4.5:1 이상)

SERIF = "'Noto Serif KR', serif"
# 버튼 모양으로 그리는 라디오(2면 문항 선택, 3면 질문 분류)
CHOICES = ':is([class*="st-key-doc_q_"],[class*="st-key-iqcat_"])'


def _small_masthead(tab: int) -> str:
    """`tab`번째 면을 볼 때는 제호만 작게(탭 순서에 의존한다)."""
    on = f'.stApp:has([data-testid="stTab"]:nth-of-type({tab})[aria-selected="true"])'
    return (
        f"{on} .jb-box,\n{on} .jb-name p{{display:none}}\n"
        f"{on} .jb-mast{{padding:8px 0}}\n"
        f"{on} .jb-name{{text-align:left}}\n"
        f"{on} .jb-name h1{{font-size:34px}}"
    )


CSS = f"""
<style>
.stApp,.stApp p,.stApp [data-testid="stHeadingWithActionElements"]{{
  word-break:keep-all;overflow-wrap:break-word}}
[data-testid="stMain"]{{background:{BACKDROP}}}
[data-testid="stHeader"]{{background:transparent}}
[data-testid="stMainBlockContainer"]{{background:{PAPER};max-width:1180px;margin:24px auto;
  padding:28px 40px 36px;box-shadow:0 1px 0 #D8CFBC}}
[data-testid="stCaptionContainer"],[data-testid="stCaptionContainer"] p{{color:{MUTED};opacity:1}}
.jb-dateline{{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-end;
  gap:8px;font-size:13px;color:{SUB};border-bottom:1px solid {INK};padding-bottom:8px}}
.jb-demo{{border:1px solid {ACCENT};color:{ACCENT};padding:2px 8px;font-weight:700}}
.jb-mast{{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:16px;
  padding:18px 0 12px;border-bottom:4px double {INK}}}
.jb-box{{flex:0 1 200px;font-size:12px;line-height:1.7;color:{SUB};border:1px solid {INK};
  padding:8px 12px}}
.jb-box b{{display:block;color:{INK}}}
.jb-name{{flex:1 1 420px;text-align:center;container-type:inline-size}}
.jb-name h1{{margin:0;padding:0;font-family:{SERIF};font-weight:900;
  font-size:clamp(28px,11cqi,60px);white-space:nowrap;
  letter-spacing:.04em;line-height:1.1;color:{INK}}}
.jb-name p{{margin:6px 0 0;font-family:{SERIF};font-size:16px;color:{SUB}}}
[data-testid="stTabs"] [role="tablist"]{{justify-content:center;flex-wrap:wrap;gap:4px 28px;
  border-bottom:1px solid {INK}}}
[data-testid="stTabs"] [role="tablist"]::after{{display:none}}
[data-testid="stTab"] p{{font-family:{SERIF};font-size:16px;color:{SUB}}}
[data-testid="stTab"][aria-selected="true"] p{{font-weight:700;color:{INK}}}
.jb-kicker,.jb-sources>p{{margin:0 0 6px;font-size:13px;font-weight:700;letter-spacing:.08em;
  color:{ACCENT}}}
[data-testid="stMarkdownContainer"] h2{{margin:0 0 18px;padding:0;font-size:34px;line-height:1.3}}
[data-testid="stMarkdownContainer"] h3{{margin:0 0 6px;padding:0;font-size:22px;line-height:1.35}}
.jb-sup{{margin-left:2px}}
.jb-sup a{{font-size:11px;font-weight:700;text-decoration:none;padding:0 2px}}
.st-key-jb-spread [data-testid="stHorizontalBlock"]{{flex-wrap:wrap;gap:0}}
.st-key-jb-spread [data-testid="stColumn"]{{box-sizing:border-box;width:auto;min-width:0;
  flex:1 1 280px;padding:8px 20px;border-right:1px solid {RULE}}}
.st-key-jb-spread [data-testid="stColumn"]:nth-child(2){{flex:1.3 1 320px}}
.st-key-jb-spread [data-testid="stColumn"]:first-child{{padding-left:0}}
.st-key-jb-spread [data-testid="stColumn"]:last-child{{padding-right:0;border-right:0}}
.st-key-jb-spread{{container-type:inline-size}}
@container (max-width:879px){{
  .st-key-jb-spread [data-testid="stHorizontalBlock"] [data-testid="stColumn"]{{flex:1 1 100%;
    padding:8px 0;border-right:0}}
}}
{CHOICES} [role="radiogroup"]{{flex-wrap:wrap;gap:10px}}
{CHOICES} [role="radiogroup"] label{{border:1px solid {INK};padding:8px 16px;margin:0}}
{CHOICES} [role="radiogroup"]
  label>div>div:not([data-testid="stMarkdownContainer"]){{display:none}}
{CHOICES} [role="radiogroup"] label:has(input:checked){{background:{INK}}}
{CHOICES} [role="radiogroup"] label:has(input:checked) p{{color:{PAPER}}}
{CHOICES} [role="radiogroup"] label:has(input:focus-visible){{
  outline:2px solid {ACCENT};outline-offset:2px}}
[class*="st-key-jb-desk-"]{{container-type:inline-size}}
[class*="st-key-jb-desk-"] [data-testid="stHorizontalBlock"]:has([class*="st-key-jb-aside-"]){{
  flex-wrap:wrap;gap:0}}
[class*="st-key-jb-desk-"] [data-testid="stColumn"]:has([class*="st-key-jb-main-"]){{
  box-sizing:border-box;width:auto;min-width:0;flex:999 1 520px;max-width:752px;
  padding:8px 32px 0 0;border-right:1px solid {RULE}}}
[class*="st-key-jb-desk-"] [data-testid="stColumn"]:has([class*="st-key-jb-aside-"]){{
  box-sizing:border-box;width:auto;min-width:0;flex:1 1 260px;padding:8px 0 0 24px}}
.jb-qhead{{border-top:1px solid {RULE};padding-top:18px;font-size:12px;font-weight:700;
  color:{SUB}}}
[data-testid="stMarkdownContainer"] h4.jb-q{{margin:6px 0 12px;padding:0;font-size:21px;
  line-height:1.55}}
.jb-ask{{color:{ACCENT}}}
.jb-two.jb-qa{{border-top:1px solid #DDD5C4;border-bottom:0;margin-bottom:8px}}
.jb-qa b{{font-size:12px;color:{SUB}}}
.jb-qa>div>div{{font-size:14px;line-height:1.75}}
[class*="st-key-jb-opinion"]{{border:1px solid {INK};background:{BOX};padding:16px 18px}}
[class*="st-key-jb-opinion"] [data-testid="stMetric"]{{border:1px solid {RULE};padding:8px 4px;
  text-align:center}}
[class*="st-key-jb-opinion"] [data-testid="stMetricLabel"]{{grid-template-columns:1fr}}
[class*="st-key-jb-opinion"] [data-testid="stMetricLabel"]>div{{justify-content:center}}
[class*="st-key-jb-opinion"] [data-testid="stMetricValue"]{{font-family:{SERIF};font-size:20px}}
.jb-bar{{display:flex;gap:3px;margin:8px 0 20px}}
.jb-bar span{{flex:1;height:8px;box-sizing:border-box;border:1px solid #8A8274}}
.jb-bar span.on{{background:{INK};border-color:{INK}}}
.jb-note{{line-height:1.7;color:{SUB}}}
[data-testid="stMarkdownContainer"] .jb-note{{font-size:14px}}
.jb-lead{{font-size:16px;line-height:1.85}}
.jb-two{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));border-top:2px solid {INK};
  border-bottom:1px solid {INK};margin-bottom:12px}}
.jb-two>div{{padding:10px 18px 6px 0}}
.jb-two>div+div{{padding:10px 0 6px 18px;border-left:1px solid {RULE}}}
[data-testid="stMarkdownContainer"] .jb-two h4{{margin:0 0 6px;padding:0;font-size:17px}}
.jb-two div+div h4{{color:{ACCENT}}}
.jb-two ul{{margin:0;padding-left:18px}}
.jb-two li{{font-size:14px;line-height:1.8}}
.jb-outline{{list-style:none;margin:0 0 12px;padding:0}}
.jb-outline li{{display:flex;gap:16px;margin:0;padding:12px 0;border-bottom:1px solid #DDD5C4}}
.jb-outline .jb-num{{flex:0 0 28px;font-size:22px}}
.jb-outline p{{margin:2px 0 0;font-size:14px;line-height:1.75;color:#3A3630}}
.jb-material{{padding:12px 0;border-bottom:1px solid #DDD5C4}}
.jb-material>div{{display:flex;justify-content:space-between;align-items:baseline;gap:8px;
  font-size:15px}}
.jb-material p{{margin:6px 0 0;font-size:13px;line-height:1.7;color:#3A3630}}
.jb-tag.jb-second{{border-color:#8A8274;color:{SUB};font-weight:400}}
.jb-hook{{margin:0;padding:12px 0;border-bottom:1px solid #DDD5C4;line-height:1.7}}
[data-testid="stMarkdownContainer"] .jb-hook{{font-size:14px}}
@container (max-width:839px){{
  [class*="st-key-jb-desk-"] [data-testid="stHorizontalBlock"]:has([class*="st-key-jb-aside-"])
    >[data-testid="stColumn"]{{flex:1 1 100%;max-width:100%;padding:8px 0 0;border-right:0}}
  .jb-two{{grid-template-columns:1fr}}
  .jb-two>div+div{{padding-left:0;border-left:0}}
}}
{_small_masthead(2)}
{_small_masthead(3)}
.jb-conn{{font-size:12px;color:{MUTED}}}
.jb-dot{{margin-left:4px;cursor:default}}
.jb-dot-on{{color:#2E7D32}}
.jb-dot-off{{color:#C62828}}
.jb-profile{{font-size:14px;line-height:1.7;color:{SUB}}}
.jb-footnote{{line-height:1.7;color:{MUTED}}}
[data-testid="stMarkdownContainer"] .jb-footnote{{font-size:12px}}
.jb-fin-wrap{{overflow-x:auto}}
.jb-fin{{width:100%;border-collapse:collapse;font-size:13px;font-variant-numeric:tabular-nums}}
.jb-fin th,.jb-fin td{{border:0;border-bottom:1px solid #DDD5C4;padding:6px 0 6px 6px;
  text-align:right;white-space:nowrap}}
.jb-fin tr>th:first-child{{text-align:left;padding-left:0}}
.jb-fin thead th{{border-top:2px solid {INK};border-bottom:1px solid {INK}}}
.jb-fin tbody tr:last-child>*{{border-bottom:2px solid {INK}}}
.jb-fin .jb-yoy{{color:{MUTED}}}
.jb-fq-q{{margin:10px 0 4px;font-size:13px;font-weight:700;color:{SUB}}}
.jb-fq-sentence{{margin:0 0 8px;font-size:15px;font-weight:700;line-height:1.7;color:{INK}}}
.jb-fin tbody td:first-child{{text-align:left;padding-left:0}}
.jb-article{{border-bottom:1px solid #DDD5C4;padding-bottom:10px;margin-bottom:10px}}
.jb-article>span{{font-size:11px;font-weight:700;color:{MUTED}}}
[data-testid="stMarkdownContainer"] .jb-article h4{{margin:2px 0 4px;padding:0;font-size:17px}}
.jb-article p{{margin:0;font-size:14px;line-height:1.75}}
.jb-gaps{{list-style:none;margin:0 0 10px;padding:0}}
.jb-gaps li{{display:flex;justify-content:space-between;align-items:center;gap:12px;margin:0;
  padding:9px 0;border-bottom:1px solid #DDD5C4;font-size:14px}}
.jb-mark{{display:flex;align-items:center;gap:8px;white-space:nowrap;color:{INK}}}
.jb-mark>span{{display:flex;gap:3px}}
.jb-mark i{{width:10px;height:10px;box-sizing:border-box;border:1px solid currentColor}}
.jb-mark i.on{{background:currentColor}}
.jb-partial .jb-mark{{color:#6B5A2E}}
.jb-none .jb-mark{{color:{ACCENT}}}
.jb-fit{{border:1px solid {INK};background:{BOX};padding:10px 14px;margin:0 0 12px}}
.jb-fit b{{font-size:12px;letter-spacing:.08em;color:{ACCENT}}}
.jb-fit p{{margin:4px 0 0;font-size:14px;line-height:1.75}}
.jb-brief-head{{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;
  gap:8px;border-top:1px solid {INK};padding-top:14px;font-size:12px;color:{MUTED}}}
.st-key-jb-download{{border-top:1px solid {INK};margin-top:14px;padding-top:12px;
  align-items:flex-end}}
.jb-briefs{{list-style:none;margin:0;padding:0;display:grid;column-gap:32px;
  grid-template-columns:repeat(auto-fit,minmax(min(360px,100%),1fr))}}
.jb-briefs li{{display:flex;justify-content:space-between;gap:12px;margin:0;padding:8px 0;
  border-bottom:1px dotted #BDB3A0;font-size:14px}}
.jb-briefs li span{{white-space:nowrap;color:{MUTED}}}
.jb-points{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));
  border-top:1px solid {RULE};border-bottom:1px solid {INK};margin-bottom:8px}}
.jb-point{{padding:16px 20px 4px;border-right:1px solid {RULE}}}
.jb-point:first-child{{padding-left:0}}
.jb-point:last-child{{padding-right:0;border-right:0}}
.jb-point-head{{display:flex;align-items:baseline;justify-content:space-between;gap:8px;
  margin-bottom:6px}}
.jb-num{{font-family:{SERIF};font-size:30px;font-weight:700;color:{ACCENT}}}
.jb-tag{{font-size:12px;font-weight:700;border:1px solid {INK};padding:1px 8px}}
.jb-point p{{font-size:15px;line-height:1.75}}
[data-testid="stMarkdownContainer"]:has(.jb-points){{container-type:inline-size}}
@container (max-width:720px){{
  .jb-points{{grid-template-columns:1fr}}
  .jb-points .jb-point{{padding:16px 0 4px;border-right:0;border-bottom:1px solid {RULE}}}
  .jb-points .jb-point:last-child{{border-bottom:0}}
}}
.jb-sources{{margin-top:22px;padding-top:12px;border-top:4px double {INK};font-size:12px;
  line-height:1.8;color:{SUB}}}
.jb-sources ol{{list-style:none;margin:0;padding:0}}
.jb-sources li{{margin:0;padding:0;font-size:12px;scroll-margin-top:80px}}
.jb-sources li b{{color:{ACCENT};margin-right:6px}}
.jb-notebox{{display:flex;gap:12px;align-items:baseline;border:1px solid {INK};
  background:{BOX};padding:10px 14px;margin:0 0 12px;font-size:14px;line-height:1.7;color:{INK}}}
.jb-notebox>strong{{white-space:nowrap;font-size:13px}}
.jb-notebox-error{{border:3px solid {ACCENT}}}
.jb-notebox-error>strong{{color:{ACCENT}}}
.jb-notebox-warning{{border:3px solid {INK}}}
.jb-count{{font-size:13px;color:{MUTED};margin:0 0 12px}}
.jb-sr{{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);
  white-space:nowrap}}
.jb-fail{{color:{ACCENT};font-weight:700}}
[data-testid="stMarkdownContainer"] code{{font-size:.9em}}
.jb-notice{{margin-top:24px;padding-top:10px;border-top:4px double {INK};font-size:12px;
  line-height:1.8;color:{SUB}}}
[role="tabpanel"]:has(.jb-sources) .jb-notice{{margin-top:10px;padding-top:0;border-top:0}}
</style>
"""
