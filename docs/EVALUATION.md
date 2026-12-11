# 평가 — JobBrief

"만들었다"에서 끝나지 않고 "얼마나 정확한지 측정했다"를 보여주기 위한 문서다. 결과는 `data/eval/results/`에 날짜별로 저장하고 README에 최신 수치를 적는다.

## 1. 평가 항목 요약

| # | 대상 | 데이터셋 | 지표 | 목표 |
|---|---|---|---|---|
| E1 | 재무 수치 | 기업 10곳 × 3년 × 핵심 지표 4개 (골든셋) | 정확 일치율 | ≥ 95% |
| E2 | 재무 자연어 질의 (P1) | 질문 30개 + 정답 | 정답률, SQL 실행 오류율 | ≥ 85% |
| E3 | 사업보고서 검색 | 질문 30개 + 정답 청크/섹션 | Recall@5, MRR | Recall@5 ≥ 0.8 |
| E4 | 리스크 답변 근거성 | E3 질문에 대한 생성 답변 | 인용 정확도(인용 청크가 주장을 뒷받침하는가), 출처 누락률 | ≥ 90%, 0% |
| E5 | 공고 파싱 | 실제 공고 15건 수작업 라벨 | 요구 역량 추출 Precision/Recall/F1 | F1 ≥ 0.8 |
| E6 | 갭 분석 | 공고 5건 × 가상 이력서 3종 | 루브릭 점수 (사람 + LLM-judge) | 평균 ≥ 4/5 |
| E7 | 첨삭 피드백 | 샘플 자소서 10개 | 루브릭 점수, 대필 여부 위반 0건 | 평균 ≥ 4/5 |
| E8 | 성능 | 브리프 생성 10회 | p50/p95 지연, 회당 토큰·비용 | p50 ≤ 60초 |

## 2. 데이터셋 만드는 법

### E1 재무 골든셋 (`data/eval/financial_golden.csv`)
- 컬럼: `corp_name, corp_code, year, fs_div, metric, expected_value, source_note`
- 정답은 DART 사업보고서 원문 재무제표에서 직접 확인해 입력한다(파이프라인 결과를 정답으로 쓰지 않는다).
- 업종을 섞는다: 제조(삼성전자, 현대차), IT(네이버, 카카오), 금융(KB금융, 삼성생명), 유통, 바이오 등. 금융업을 반드시 포함한다(계정 구조가 달라서).

### E3/E4 RAG 질문셋 (`data/eval/rag_questions.jsonl`)
```json
{"id": "r01", "corp_name": "삼성전자", "question": "메모리 사업의 주요 위험 요인은?", "relevant_sections": ["II. 사업의 내용 > ..."], "key_facts": ["..."]}
```

### E5 공고 라벨 (`data/eval/postings/*.json`)
- 공고 원문 텍스트 + 정답 `requirements` 목록. 역량 이름은 정규화 사전(`data/eval/skill_aliases.json`)으로 매칭한다("파이썬" = "Python").

### E6/E7 루브릭 (`data/eval/rubrics.md`)
- 갭 분석: 정확성(실제 이력서 내용과 일치), 근거성(경험 ID가 맞는가), 실행 가능성(보완 방법이 구체적인가), 누락 없음, 과장 없음. 각 1~5점.
- LLM-judge는 사람 평가 10건과 상관을 확인한 뒤에만 신뢰한다.

## 3. 실행

```bash
uv run python scripts/run_eval.py --suite financial
uv run python scripts/run_eval.py --suite rag
uv run python scripts/run_eval.py --suite posting
uv run python scripts/run_eval.py --all
```

출력: 콘솔 요약 표 + `data/eval/results/{date}_{suite}.json` + 실패 사례 목록.

## 4. 개선 기록

실패 사례 → 원인 → 조치 → 재평가 결과를 `docs/EVAL_LOG.md`에 남긴다. 포트폴리오에서 가장 설득력 있는 부분이 이 기록이다.
예: "금융업 매출 계정 누락 → account_id 대체 규칙 추가 → E1 88% → 97%"
