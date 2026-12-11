# Phase 3 — 최근 공시와 뉴스

"요즘 이 회사는" 섹션을 만들어줘. 최근 공시(DART)와 뉴스(네이버 검색 API)를 모아 노이즈를 걸러내고 주제별로 요약한다. CLAUDE.md 6장 1번(뉴스 원문 저장 금지)을 반드시 지켜.

## 할 일

1. **`data/news/client.py`: `NaverNewsClient`**
   - `search(query, display=100, start=1, sort="date"|"sim") -> list[NewsItem]`
   - 헤더 인증, 타임아웃, 재시도, 하루 단위 캐시(`data/raw/news/`)
   - `NewsItem`: title, description, link, originallink, pub_date(datetime) — 이 외 필드 저장 금지

2. **`data/news/cleaner.py`**
   - HTML 태그(`<b>`), 엔티티(`&quot;` 등) 제거
   - 기간 필터 (`NEWS_LOOKBACK_DAYS`)
   - 중복 제거: 같은 originallink 또는 제목 유사도(rapidfuzz) 임계값 이상
   - 노이즈 필터: 주가 시황 패턴("특징주", "신고가", "목표주가", "장중", "코스피" 등)은 설정 가능한 목록으로, 회사명이 제목/요약에 없는 기사 제외
   - 필터 결과 통계(전체/중복/노이즈/최종)를 로그로 남김

3. **최근 공시**
   - `analysis/news.py`에서 `DartClient.disclosures()`로 최근 N일 공시 조회
   - 정기보고서(분기·반기)는 요약 대상에서 낮은 우선순위, 주요사항보고서·자율공시는 높은 우선순위
   - 공시 링크는 DART 뷰어 URL을 rcept_no로 구성 (형식은 DART 사이트에서 확인)

4. **`analysis/news.py`: `build_news_digest(company_name, corp_code | None) -> list[NewsTopic]`**
   - 입력 항목마다 `item_id`(n1, n2..., d1, d2...)를 부여해서 LLM에 전달
   - 프롬프트: `prompts/analysis/news_digest.md`
   - LLM은 주제별로 묶고 요약하며 근거로 `item_id`만 반환 → 코드에서 `Citation`으로 변환, 존재하지 않는 ID는 제거, 근거 없는 주제는 제거
   - 기사가 하나도 없으면 빈 리스트 + 로그 (예외 아님)
   - corp_code가 없으면(비상장 등) 뉴스만 사용

5. **`scripts/news_digest.py`**: `--corp "삼성전자" --days 60` 실행 시 주제별 요약과 링크 출력

6. **테스트**
   - 정제(태그/엔티티), 중복 제거, 노이즈 필터, 기간 필터
   - FakeLLM으로 ID → Citation 변환과 잘못된 ID 제거 검증

## 완료 조건
- [ ] `uv run pytest -q` 통과
- [ ] 실제 회사 2곳에 대해 스크립트 실행 시 3~6개 주제, 각 주제에 링크 1개 이상
- [ ] `data/raw/news/` 캐시에 본문 필드가 없음을 확인
- [ ] ROADMAP Phase 3 체크

먼저 계획과 노이즈 필터 패턴 초안을 보여주고 승인받은 뒤 구현해줘.
