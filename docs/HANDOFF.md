# 인수인계 메모 (2026-12-24)

다음 세션이 처음 읽는 메모다. 규칙은 `CLAUDE.md`, 상세 기록은 `ROADMAP.md`·`EVALUATION.md`·`EVAL_LOG.md`·`USAGE_LOG.md`에 있고 여기에는 옮겨 적지 않는다.

## 현재 상태

- 브랜치 `main`, 마지막 코드 변경 `525ccbf`(push 완료). `uv run pytest -q` 1054 통과(통합 3개 제외), `ruff check`·`ruff format --check` 통과.

| Phase | 상태 |
|---|---|
| 10 CI · 11 데모 · 12 재무 질의 | 완료 |
| 13 모의 면접 | 완료. E9 최종 판정 "미정"(아래) |
| 14 평가 데이터 분석 | 1~5단계 완료. ROADMAP의 Phase 14 상위 체크박스는 비어 있다(남은 것은 E1 8행 사람 재대조) |
| 15 첨삭 v3 | 완료. C4 충족(0/48), J6 "미정"(아래) |
| 17 실제 사용 | 완료. E5-실사용 기록. E5(F1)는 미측정 |
| 18 근거 검증 노드 | 완료. "목표 미달", S3 "판정 불가". `VERIFY_RISKS` 기본값 false 유지 |

## 남은 일

1. **개발기 작성** (번호 없음, 시작 전).
2. **Phase 16. 면 사이 연결** (선택, 계획 전). 착수하면 계획부터 보여 주고 승인받는다.

ROADMAP에는 Phase 4·5·7·8·9의 실제 데이터 확인·골든셋 항목 등 비어 있는 체크박스가 더 있다. Phase 17의 "전제하지 않게 한다" 줄은 Phase 15에서 반영했지만 J6 판정이 없어 비워 두었다.

## 미정 판정

| 항목 | 상태 | 확정하려면 |
|---|---|---|
| E9 (모의 면접) | "미정 — 달성 불가"(C3·C4 미충족, Q1·Q2·Q4 사람 판정 4/16) | **할 일 아님.** 사용자 결정으로 이 결과에서 종료. C3은 v2(E9-a 한정), C4는 Phase 15에서 따로 충족했고 E9 판정은 바꾸지 않는다 |
| J6 (질문 전제) | "미정"(사람 판정 0/15). Claude 판정 "예" 0/15는 보조 지표 | 사람이 15건 판정 → `uv run python scripts/phase15.py analyze --human <채운 시트>`. 시트 `data/processed/phase15_raw/sheet/j6_sheet.csv` |
| Phase 18 S3 (사람 표본) | "판정 불가"(30건을 Claude가 채움) | 사람이 30건 판정 → 새 ID 시트(`sheet_id`·`run`·`item_id`·`human_verdict`·`human_note`)에 옮김 → `scripts/phase18.py analyze --runs <회차 폴더...> --human <새 ID 시트>`. 판정 시트 `data/processed/phase18_raw/sheet/human_judging_sheet.csv`(방법은 같은 폴더의 안내문). S1 미달이라 판정 문장은 바뀌지 않는다 |

**사람 판정 전 주의**

- 두 시트 폴더는 git에서 제외되어 **이 PC에만 있다.**
- J6 시트에는 Claude의 답(`premise_yes_no`, `judged_by`, `memo`)이 이미 들어 있다. 사본을 만들어 세 열을 비운 뒤 판정한다. 채워진 시트를 `--human`에 넣으면 사람 판정으로 계산된다.
- Phase 18 판정 시트도 30행 모두 Claude의 답이 들어 있다. 사본에서 `판정(1·2·3)`·`메모` 열을 비우고 판정한다. 커밋된 `data/eval/phase18_human_sheet_ids_2026-12-23.csv`는 Claude 판정(`judged_by=claude`)이라 `--human`에 넣지 않고, 덮어쓰지 않는다.
- 판정 규칙은 `EVALUATION.md`의 사전 등록 절 그대로이며 결과를 본 뒤 바꾸지 않는다.

## 데모 (https://jobbrief-demo.streamlit.app/)

- **Reboot 필요 여부: 필요(2026-12-24 현재 반영 확인 안 됨).** share.streamlit.io에서 jobbrief-demo의 ⋮ → Reboot app.
- 확인할 것: 가상식품 브리프의 머리기사 1·2칸이 "데이터 없음:" 없이 "DART에서 회사를 찾지 못했습니다…"로 시작하는지.
- 데모 예시의 예상 질문은 Phase 15 전에 만든 것이라 "상세: 질문 전제 확인"은 데모에 나타나지 않는다.
- README의 `demo_b_no_data.png`는 `0697929` 화면이다(이후 변경은 이 화면에 영향 없음).

## 작업할 때

- 기존 파일은 Edit 도구로만 수정한다. 커밋·push는 사용자가 요청할 때만 한다. 유료 호출은 승인과 상한이 있을 때만 한다.
- 공개 저장소다. 실제 사용(E5-실사용)의 회사명·공고·이력서 내용·화면은 올리지 않는다.
- 평가 결과를 새로 커밋할 때는 `scripts/phase14_redact.py`로 변환·검사한다.
