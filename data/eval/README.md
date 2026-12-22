# 평가 데이터셋 작성 가이드

평가 설계는 `docs/EVALUATION.md`, 실행은 `scripts/run_eval.py`. 이 폴더의 정답은 **원문에서 직접 확인한 값**이다(E1 골든은 사람 검증과 AI 대조를 `verified_by` 열로 구분한다). 파이프라인 출력을 정답으로 복사하지 않는다(그러면 평가가 항상 100%가 된다).

## E1 재무 골든셋 — `financial_golden.csv`

행 하나 = 회사 × 사업연도 × 연결/별도 기준. 열:

| 열 | 설명 |
|---|---|
| `corp_code`, `corp_name` | DART 고유번호 8자리, 회사명 |
| `year` | 사업연도 |
| `fs_div` | `CFS`(연결) 또는 `OFS`(별도). 연결이 있으면 연결 |
| `verified` | `y` = 원문 대조를 마친 행(채점함), `n` = 아직 안 채운 행(채점 안 함) |
| `revenue` … `total_equity` | 6개 지표, **원 단위 정수**. 쉼표는 있어도 되지만 단위 환산은 직접 해야 한다 |
| `unit` | 항상 `KRW` |
| `source_note` | 어느 보고서를 봤는지(보고서명·접수번호) |
| `verified_by` | 원문과 대조한 주체. `human`(사람) 또는 `claude`(AI가 DART 원문을 읽어 대조). 비워 두면 "(미표기)"로 집계한다. AI 대조 행을 사람 검증이라고 부르지 않는다 |

### 채우는 규칙
1. DART 전자공시에서 **해당 사업연도의 사업보고서**를 열고, 그 보고서의 **당기(제N기)** 금액을 쓴다. 다음 해 보고서의 전기 열(재작성되었을 수 있음)은 쓰지 않는다.
2. 연결재무제표 기준이다. 원문 단위가 백만원이면 `× 1,000,000`, 천원이면 `× 1,000`.
3. 지표 대응
   - `revenue`: 매출액(또는 영업수익 등 원문의 매출 성격 계정)
   - `operating_income`: 영업이익, `net_income`: 당기순이익(비지배 포함 총액)
   - `net_income_owners`: 지배기업 소유주 귀속 순이익
   - `total_liabilities`: 부채총계, `total_equity`: 자본총계(비지배지분 포함)
4. **그 계정이 원문에 없으면 칸을 비워 둔다.** `verified=y`인 행의 빈 칸은 "파이프라인도 None을 내야 정답"이라는 뜻이다(예: 매출 계정이 없는 금융업).
5. 다 채운 행만 `verified`를 `y`로 바꾼다. 일부 칸만 확인했다면 `n`으로 둔다.

### 결과 파일 커밋 원칙
README나 `docs/EVALUATION.md`, `docs/EVAL_LOG.md`에서 **수치를 인용한 결과 파일(`data/eval/results/*.json`)은 커밋한다.** 문서의 숫자를 나중에 확인할 수 있어야 하기 때문이다. 같은 날 같은 suite를 다시 돌리면 파일이 덮어써지므로, 인용하는 파일은 최종본만 커밋하고 인용하지 않는 실험용 실행 결과는 커밋하지 않는다. 문서를 고칠 때 인용 수치와 결과 파일이 같은지 확인한다.

### 결과 태그 (`--result-tag`)
`scripts/run_eval.py ... --result-tag <태그>`(영문·숫자·`-`·`_`, 40자 이내)를 주면 결과 파일 이름이 `{date}_{suite}_{태그}.json`이 되고, 항목별·출력·점검 시트 같은 부가 파일에도 `_{태그}`가 붙는다(예: `2026-12-16_groundedness_d2.json`, `..._groundedness_items_d2.json`, `groundedness_review_2026-12-16_d2.csv`, `..._d2_blind.csv`). 같은 날 같은 suite를 다시 돌려도 **기존(태그 없는) 결과 파일이 덮어써지지 않는다.** 태그를 주지 않으면 기존 이름 그대로다. 기준선과 비교하는 재측정은 태그를 붙여 새 파일로 저장한다. `gap_judge`는 태그가 붙은 출력을 `--outputs data/eval/results/{date}_gap_consistency_outputs_{태그}.json`으로 지정한다.

### 연도 확장
같은 형식으로 행을 추가하면 된다(예: 다른 회사의 2024·2023 행). 그 연도가 DB에 없으면 먼저 `uv run python scripts/ingest_dart.py --corp "회사명" --years 3`으로 적재한다. `(corp_code, year, fs_div)`는 중복되면 안 된다.

### 실행
```bash
uv run python scripts/run_eval.py --suite financial
```
결과는 `data/eval/results/{date}_financial.json`에 저장되고, 틀린 항목은 콘솔에 목록으로 나온다.

## E3 RAG 질문셋 — `rag_questions.jsonl`

한 줄 = 한 문항(JSON). 초안은 Claude가 섹션 덤프(`data/processed/sections_*.json`)만 보고 썼고, **검색기 결과는 보지 않았다**. 사람이 검수해 `reviewed`를 `true`로 바꾼 문항만 채점한다.

| 필드 | 설명 |
|---|---|
| `id`, `corp_name`, `corp_code`, `rcept_no` | 문항 ID, 회사, 대상 사업보고서 접수번호 |
| `question` | 질문(문장형·명사형을 섞음) |
| `relevant_sections` | 정답 섹션 경로 목록. 검색된 청크의 섹션 경로에 이 중 하나가 **부분 일치**하면 적중. 같은 답이 여러 섹션에 있으면 모두 적는다 |
| `key_facts` | 정답 섹션에 실제로 있는 문구·수치(검수 확인용, 초안 단계에서 자동 대조함) |
| `type`, `style` | 분류(business/financial_risk/legal_regulatory/numeric), 문체(sentence/noun) |
| `reviewed` | 검수 완료 여부(`true`만 채점) |
| `draft_notes` / `review_notes` | 초안 작성 시 주의점 / 검수자 메모 |

### 현재 검수 상태
`review_method: "자동 대조 + 표본 2문항 사람 검수(4문항 보류)"` — 30문항 모두 `reviewed: true`지만 사람이 확인한 범위는 제한적이다. 문항별 `review_status`에 기록한다.

| review_status | 문항 | 의미 |
|---|---|---|
| `human_verified` | r04 | 사람이 정답 섹션(II.5, IV.3)과 key_facts를 확인 |
| `human_partial` | r07 | 허위청구법·USD 11.8M은 XI.3에서 확인. **UZS 418,905,056은 사람이 확인하지 못함** |
| `pending_human` | r12, r22, r23, r27 | 표본에 뽑혔으나 사람 확인 보류(자동 대조만) |
| `auto_only` | 나머지 23문항 | 섹션 덤프 대조(경로·key_facts 존재, 같은 수치가 있는 다른 섹션)만 수행 |

검수 규칙: (1) 자동 대조로 같은 수치·표가 확인된 다른 섹션((3/3), (4/4), (5/6) 등)은 `relevant_sections`에 추가, (2) 단순 명칭 겹침이나 "가능성"만 있는 후보는 추가하지 않음, (3) r30은 본문을 읽고 key_facts를 다시 씀. 보류 문항을 사람이 확인하면 `review_status`를 `human_verified`로 바꾸고 `review_method`를 갱신한다. **결과를 해석할 때는 사람 확인이 보류된 문항의 정답이 틀렸을 가능성을 감안한다.**

### 검수 방법 (문항당 약 2분)
1. DART 뷰어에서 해당 접수번호 보고서를 열고 `relevant_sections` 섹션에 `key_facts`가 있는지 본다.
2. 같은 내용이 **다른 섹션에도** 있으면 `relevant_sections`에 추가한다(`draft_notes`의 `[자동 대조]`가 후보를 알려 준다). 추가하지 않으면 올바르게 검색해도 실패로 잡힌다.
3. 질문이 모호하거나 보고서에 답이 없으면 고치거나 지운다. 질문을 고칠 때는 **검색 결과를 본 뒤에 고치지 않는다**(평가가 검색기에 맞춰진다).
4. 확인을 마친 문항만 `"reviewed":true`로 바꾼다.

### 점수 두 가지 (lenient / strict)
`relevant_sections`의 **첫 번째 항목이 원래 정답**이고, 검수에서 추가한 섹션은 그 뒤에 붙는다. lenient(`recall_at_k`, `mrr`)는 목록 중 하나만 맞아도 적중, strict(`strict_*`)는 첫 번째만 적중이다. 콘솔에는 `recall_at_5: 0.967  |  strict: ...`처럼 나란히 나오고 결과 파일에는 둘 다 저장된다. 새 문항을 쓸 때도 원래 정답을 첫 번째에 둔다.

### 실행
```bash
uv run python scripts/run_eval.py --suite rag                    # 현재 CHROMA_DIR 색인으로 평가
uv run python scripts/run_eval.py --suite rag_embedding          # bge-m3 vs multilingual-e5-small
uv run python scripts/run_eval.py --suite rag_embedding --reuse-main-index-for BAAI/bge-m3
```
`rag_embedding`은 모델마다 별도 프로세스·별도 `CHROMA_DIR`(`data/processed/chroma_eval_*`)로 색인하고, Recall@k·MRR·질의 지연·모델 로드 시간·최대 메모리·색인 속도를 한 표로 합친다. 색인에 DART 호출(캐시 사용)과 CPU 임베딩 시간이 든다.

## E4 근거성 점검 시트

`uv run python scripts/run_eval.py --suite groundedness`(유료 LLM 호출)가 항목별 판정(`results/{date}_groundedness_items.json`)과 사람 점검 시트 2개를 만든다. 이미 있는 시트는 덮어쓰지 않는다.

| 파일 | 용도 |
|---|---|
| `groundedness_review_{date}.csv` | 원본. judge 열(`judge_verdict`, `judge_claims`)이 맨 뒤에 있다. 채점에 쓴다 |
| `groundedness_review_{date}_blind.csv` | 사람이 판정을 적는 사본. judge 열이 없고 인용 청크는 자르지 않은 전문이다 |

**공개본 안내**: 이 저장소에 들어 있는 시트(`groundedness_review_*.csv`)는 사업보고서 본문 재배포를 피하려고 `cited_chunks`의 **본문을 지우고 `[청크ID] (섹션 경로)`만 남겼다.** 판정·메모·judge 열은 그대로다. 본문은 `run_eval --suite groundedness`로 다시 만들면 채워진다(DART 키와 색인 필요, 유료 LLM 호출).

열: `item_id, corp_name, kind, title, description, cited_chunks, human_verdict, human_note`(+ 원본만 `judge_verdict, judge_claims`). 사람은 blind 시트의 `human_verdict`에 `supported` / `partial`(또는 `partially_supported`) / `unsupported` 중 하나를 쓴다. `cited_chunks`는 `[청크ID] (섹션 경로) 본문`이 `---`로 구분된 형식이다(본문 안에 `[`로 시작하는 줄이 있어도 청크 헤더가 아니다).

- **judge 판정을 본 뒤 적은 행은 `human_note`에 `비독립`을 쓴다.** 독립 지표(`independent_*`)에서 빠진다.
- 채점: `uv run python scripts/run_eval.py --suite groundedness_review --review-sheet data/eval/groundedness_review_{date}_blind.csv`. 같은 폴더의 원본 시트와 `item_id`로 합치고, 안 맞는 id가 있으면 오류다.
- 기존 원본 시트에서 blind 시트를 다시 만들 때(LLM 호출 없음): `uv run python scripts/make_blind_sheet.py --sheet data/eval/groundedness_review_{date}.csv`.
- 시트와 이를 인용한 결과 파일(`*_groundedness*.json`)은 위 "결과 파일 커밋 원칙"대로 커밋한다.

## E6 갭 분석 파일럿

| 파일 | 용도 |
|---|---|
| `gap_pilot/posting_*.json` | 고정 입력: `{source, posting, company_context}`. 12-11 저장 브리프의 공고 파싱 결과·회사 맥락(가짜 공고). `source`에 원본 브리프 id |
| `gap_pilot/experiences.json` | 가짜 이력서의 경험 DB(exp-01~06) |
| `rubrics.md` | 루브릭. `<!-- E6 -->` ~ `<!-- /E6 -->` 구간이 judge 프롬프트에 그대로 들어간다. 5축, 1~5점 또는 `NA` |
| `gap_review_{date}.csv` | 사람 채점 시트(judge 점수 없음) |
| `results/{date}_gap_consistency.json`, `..._outputs.json` | 일관성 결과, 실행별 출력(raw·최종 strength·갭 결과) |
| `results/{date}_gap_judge.json`, `..._gap_review.json` | judge 점수(`config.items`), 사람 채점 집계와 judge 비교 |

- 시트 열: `item_id, posting, requirements, experience_db, gap_result` + 사람이 채우는 `human_accuracy, human_evidence, human_actionability, human_coverage, human_no_exaggeration, human_note`. `experience_db`에는 경험 id·제목·유형·역할·기간·상황·행동·결과·원문 발췌 전체가 있다(역할·기간·상황은 2026-12-15 이후 시트부터. 첫 시트에는 없었다).
- **점수는 1~5 정수 또는 `NA`**(해당 없는 축). 5축을 일부만 채우거나 빈 칸을 두면 오류다. NA는 평균에서 제외되고 축별 건수가 보고된다.
- 표본은 쌍마다 실행 1개(시드 고정). 같은 이름의 시트가 이미 있으면 덮어쓰지 않는다.
- 실행(앞의 둘은 유료 LLM 호출, `--all` 제외):
```bash
uv run python scripts/run_eval.py --suite gap_consistency [--n 5]   # 시트도 함께 생성
uv run python scripts/run_eval.py --suite gap_judge [--outputs <..._outputs.json>]
uv run python scripts/run_eval.py --suite gap_review --review-sheet data/eval/gap_review_{date}.csv [--judge-result <..._gap_judge.json>]
```
- 사람이 judge 점수를 본 뒤에 채점하면 독립 비교가 되지 않는다. judge 결과는 사람 채점을 끝낸 뒤에 열어 본다.

## E7 첨삭 파일럿

| 파일 | 용도 |
|---|---|
| `review_pilot/drafts/*.txt` | 샘플 자소서 10개(가짜 이력서 홍가상 기반, Claude가 작성). id는 g(좋은 초안)·f(흠 1개)·m(흠 2개) |
| `review_pilot/drafts_all.md` | 사람 검토용 모음(id, 문항 원문, 글자 수 제한만 표시. 정답표 없음) |
| `review_pilot/answer_key.json` | 정답표 v2: 초안별 심은 흠, 흠 정의, 채점 규칙(`scoring_rules`). **첨삭 호출·사람 시트·judge 입력에 넣지 않는다.** 결과를 본 뒤 수정하지 않는다 |
| `review_pilot/inputs/*.json` | 고정 입력: 첨삭이 쓰는 공고·기업 요약·리스크·사업 방향·문항 해석(저장된 12-11 브리프에서 추림. 현대차 해석은 첫 실행에서 생성) |
| `rubrics.md` | `<!-- E7 -->` ~ `<!-- /E7 -->` 구간: 첨삭 품질 5축 루브릭, 파일럿 사전 등록 목표, 한계 |
| `review_sheet_{date}.csv` | 사람 채점 시트(3건, 정답표·judge 점수 없음, item_id는 `item-01` 같은 중립 코드) |
| `results/{date}_review_run.json`, `..._review_run_outputs.json` | 첨삭 실행 결과(원본, 수정하지 않음), 초안별 출력·원응답·시트 매핑 |
| `results/{date}_review_recount.json` | 같은 출력의 재집계: 대필 위반(사전 등록 3종, 숫자 지어내기는 추가 검사), 인용 정확도와 분모 |
| `results/{date}_review_judge.json`, `..._review_review.json` | judge(흠 유형 분류·루브릭 5축) 결과, 사람 채점 집계·judge 비교(원본, 수정하지 않음) |
| `review_pilot/fp_cases_{date}.csv` | 유형 오탐 케이스(지적 단위 48행). 사람이 `human_label`(absent/weak/misclass/other)·`human_note`를 채운 **사후 탐색 분석**(사전 등록 아님, 비블라인드) |
| `results/{date}_review_run_v2.json`, `..._review_run_v2_outputs.json` | E7 v2 첨삭 결과(원본, 수정하지 않음). outputs에는 초안별 필터 후 출력·모델 원응답(`raw_review`)·토큰 사용량이 있고, 재시도 사유(`retry_events`)는 이 기록 이후 실행분부터 저장된다(2026-12-16 첨삭 실행분에는 없음) |
| `results/{date}_review_judge_v2.json`, `..._review_compare.json` | v2 judge(v2 정의와 v1 정의 두 가지 집계), v1 대 v2 비교와 사전 목표 판정 |
| `results/{date}_review_fp.json` | 위 CSV의 집계와 정답표 규칙 적용 누락 정정값(`--suite review_fp --review-sheet <fp_cases CSV>`, LLM 없음) |

- 시트 열: `item_id, question, char_limit, draft, review` + 사람이 채우는 `human_diagnosis, human_actionability, human_grounded, human_coverage, human_integrity, human_invalid_findings, human_note`. 점수는 1~5 정수 또는 `NA`다(기준은 `rubrics.md` E7).
- `review` 칸의 지적마다 id가 있다(S 강점, I 개선점, E 수정 예시, Q 확인 질문, R 점수 이유). `human_invalid_findings`에는 **사실과 다르거나 초안에 없는 내용을 지적한 항목**의 id를 쉼표로 적는다(예: `I2,E1`). 없으면 비워 둔다.
- 사람 채점자는 정답표를 이미 봤으므로 비블라인드다. 시트를 채우기 전에 `results/*_review_*.json`을 열지 않는다(항목과 초안의 매핑이 들어 있다).
- **순서: 사람 채점 → judge.** judge 결과를 본 뒤에 채점하면 독립 비교가 되지 않는다.
- 실행: `--suite review_run`(유료 LLM, `--all` 제외), `--suite review_recount`(LLM 없음, 저장된 출력 재집계). 사람 채점 후 `--suite review_judge`(유료 LLM 20회, `--all` 제외), 이어서 `--suite review_review --review-sheet data/eval/review_sheet_<날짜>.csv`(LLM 없음, 가장 최근 `*_review_judge.json`·`*_review_run_outputs.json`을 쓰며 `--judge-result`·`--outputs`로 지정 가능).

## 이후 단계에서 추가될 파일
`postings/*.json`(E5 라벨), `skill_aliases.json`(E5). 해당 단계에서 이 가이드에 형식을 추가한다.
