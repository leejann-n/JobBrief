# Phase 5 — 브리프 그래프 (LangGraph)

Phase 1~4의 모듈을 LangGraph로 연결해서 "공고 + 경험 DB → JobBrief" 파이프라인을 완성해줘. docs/ARCHITECTURE.md 2.1장의 그래프를 따른다.

## 할 일

1. **`graph/state.py`**: `BriefState`
   - 입력: posting_text, (선택) corp_code_override
   - 중간: posting, company_candidates, corp_code, company, news, risks, business_direction, experiences, gaps, fit_summary
   - 메타: data_availability, errors(노드별 오류 메시지), timings(노드별 소요 시간)

2. **`graph/brief_graph.py`**
   - 노드: `parse_posting → resolve_company → [company_snapshot, news_digest, risk_analysis] 병렬 → load_experiences → gap_analysis → assemble_brief`
   - `resolve_company`
     - `search_company()` 결과가 정확히 1개거나 정확 일치면 자동 선택
     - 후보가 여러 개면 LangGraph interrupt로 사용자 선택 대기 (CLI에서는 번호 입력, UI에서는 선택 박스)
     - 없으면 corp_code=None, `data_availability.dart=False`
     - 회사는 있지만 DB에 적재되지 않았으면 `ingest_company()` + 사업보고서 색인을 그 자리에서 실행 (진행 로그)
   - **부분 실패 허용**: 병렬 노드 하나가 실패해도 그래프는 계속 진행. 실패한 섹션은 비우고 `errors`에 기록
   - 체크포인터: 개발 중에는 메모리, interrupt 재개를 위해 thread_id 사용
   - 노드별 소요 시간 기록

3. **`assemble_brief`**
   - `JobBrief` 조립, `id`(회사명-직무-날짜 슬러그), `created_at`
   - 저장: `data/user/briefs/{id}.json`
   - `render_markdown(brief) -> str`: PRD 4장의 섹션 순서대로, 인용은 각주 형태 링크로. 데이터 없음 섹션은 이유를 한 줄로 표시

4. **`scripts/make_brief.py`**
   - `--posting posting.txt [--corp-code ...] [--out brief.md]`
   - 진행 상황(노드 시작/종료, 소요 시간) 출력, 마지막에 마크다운 파일 저장 경로와 총 토큰 사용량 출력

5. **테스트**
   - FakeLLM + FakeEmbedder + 픽스처 DB로 그래프 전체 통과 테스트
   - 비상장 회사 시나리오(DART 없음) → 재무·리스크 비고 나머지 정상
   - 뉴스 노드 실패 시나리오 → errors 기록, 브리프 생성 성공
   - 회사 후보 여러 개 → interrupt 발생 → 선택 후 재개

## 완료 조건
- [ ] `uv run pytest -q` 통과
- [ ] 실제 공고(상장사) 1건으로 `make_brief.py` 끝까지 성공, 마크다운 확인
- [ ] 비상장사 공고 1건으로 "데이터 없음" 처리 확인
- [ ] 적재된 회사 기준 전체 소요 시간 기록 (목표 60초 이내)
- [ ] ROADMAP Phase 5 체크

먼저 그래프 다이어그램(mermaid)과 state 정의를 보여주고 승인받은 뒤 구현해줘.
