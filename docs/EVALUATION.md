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
| E6 | 갭 분석 | 공고 5건 × 가상 이력서 3종 | 루브릭 점수 (사람 + LLM-judge), **판정 일관성**(같은 입력 3~5회 실행 시 strength 일치율) | 평균 ≥ 4/5 |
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

#### E3 추가 항목: 임베딩 모델 비교 (bge-m3 vs multilingual-e5-small)
- 같은 질문셋·같은 청크로 `BAAI/bge-m3`(기본)와 `intfloat/multilingual-e5-small`을 비교한다. 모델마다 **`CHROMA_DIR`을 분리**해서 색인한다(저장소가 임베딩 모델 불일치를 거부한다).
- 비교 지표: Recall@5, MRR(검색 품질) + 색인 시간(청크/초), 질의 지연, 로드 시간, 최대 메모리(속도·자원).
- 사전 측정(Phase 2, CPU 전용 torch, i5-14450HX / RAM 15.6GB, 900자 청크 32개 배치 16): bge-m3 2.2청크/초·로드 후 0.8GB·인코딩 중 최대 2.3GB, e5-small 21청크/초·약 1.4GB. **검색 품질은 아직 비교 전**이다.
- 결과는 `data/eval/results/{date}_rag_embedding.json`에 저장하고, e5-small 품질이 충분하면(Recall@5 차이 ≤ 0.03) 속도 이점을 근거로 기본 모델 재검토 여부를 `docs/EVAL_LOG.md`에 남긴다.
- e5 계열은 질의 `query: `·문서 `passage: ` 접두어가 필요하며 `LocalEmbedder`가 모델명으로 자동 적용한다.

### E5 공고 라벨 (`data/eval/postings/*.json`)
- 공고 원문 텍스트 + 정답 `requirements` 목록. 역량 이름은 정규화 사전(`data/eval/skill_aliases.json`)으로 매칭한다("파이썬" = "Python").

### E6/E7 루브릭 (`data/eval/rubrics.md`)
- 갭 분석: 정확성(실제 이력서 내용과 일치), 근거성(경험 ID가 맞는가), 실행 가능성(보완 방법이 구체적인가), 누락 없음, 과장 없음. 각 1~5점.
- LLM-judge는 사람 평가 10건과 상관을 확인한 뒤에만 신뢰한다.

#### E6 추가 항목: 판정 일관성 (같은 입력 3~5회 실행 시 strength 일치율)
- 같은 (공고, 이력서) 쌍을 **입력을 바꾸지 않고 3~5회** 실행해, 요건별 `strength`(`strong`/`partial`/`none`)가 실행마다 같은지 본다. 실행 횟수 N은 시작 전에 정하고(기본 5, 비용이 크면 3) 결과 파일에 적는다.
- 지표(요건 단위): 요건 하나의 **일치율 = 가장 많이 나온 strength의 횟수 ÷ N**. 쌍별 일치율은 그 평균, 전체는 쌍 평균의 평균이다. 보조로 **전 실행이 완전히 같은 요건의 비율**도 적는다.
- 요건은 실행마다 문구가 달라질 수 있어서, E5의 정규화 사전(`skill_aliases.json`)과 같은 방식으로 같은 요건끼리 묶는다. 묶이지 않은 요건은 일치율에서 빼지 말고 **"요건 누락 건수"로 따로 센다**(실행마다 요건 목록이 달라지는 것도 불일치다).
- 근거 경험 ID 보정(근거가 없으면 `none`으로 낮추는 코드 단계)이 끝난 **최종 strength**를 비교한다. 모델의 원래 응답은 `raw` 값으로 함께 저장해, 불일치가 모델에서 오는지 코드에서 오는지 구분한다.
- 목표(안): 요건 평균 일치율 ≥ 0.9. 결과를 보기 전에 정해 두고, 못 미치면 규칙을 바꾸지 말고 불일치가 많은 요건의 원인을 정리한다. 결과는 `data/eval/results/{date}_gap_consistency.json`에 저장한다.

## 3. 실행

```bash
uv run python scripts/run_eval.py --suite financial
uv run python scripts/run_eval.py --suite rag
uv run python scripts/run_eval.py --suite posting
uv run python scripts/run_eval.py --all
```

출력: 콘솔 요약 표 + `data/eval/results/{date}_{suite}.json` + 실패 사례 목록.

## 향후 개선: GPU 임베딩

- 현재 설치된 torch는 CPU 전용 빌드(`2.15.0+cpu`)라 RTX 5060(Blackwell, compute 12.0)이 있어도 임베딩이 CPU로 돈다. 사업보고서 1건 색인에 약 3~10분(삼성전자 374청크 639초, 이마트 457청크 약 5분대).
- 후보안: CUDA 빌드 torch를 선택 설치(extra/dependency group)로 추가하고, GPU가 있으면 쓰고 없으면 CPU로 동작하게 한다.
- 확인된 제약(2026-12-11 조사): PyTorch 공식 인덱스의 Windows cp311 CUDA 빌드는 cu130 기준 `torch 2.14.1`까지이고 PyPI의 `2.15.0`용은 없었다. 즉 버전 고정 변경이 필요하다. `uv`는 이 PC에서 `--system-certs` 없이는 TLS 검증에 실패한다.
- 이번 Phase에서는 의존성을 바꾸지 않기로 했다. 색인 범위를 줄여(II·IV·XI 기본) 소요 시간을 낮추는 쪽을 택했다.
- GPU 속도는 실측하지 않았다.

## 4. 개선 기록

실패 사례 → 원인 → 조치 → 재평가 결과를 `docs/EVAL_LOG.md`에 남긴다. 포트폴리오에서 가장 설득력 있는 부분이 이 기록이다.
예: "금융업 매출 계정 누락 → account_id 대체 규칙 추가 → E1 88% → 97%"
