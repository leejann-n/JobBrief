# 데이터 소스 — JobBrief

> API 사양(엔드포인트, 파라미터, 호출 한도)은 바뀔 수 있다. 구현 전에 각 공식 문서에서 최신 사양을 확인하고 이 문서를 갱신할 것.

## 1. OpenDART (금융감독원 전자공시)

- 문서: https://opendart.fss.or.kr (개발가이드)
- 인증: `crtfc_key` 파라미터에 API 키
- 호출 한도: 키당 일일 한도가 있다(공식 문서에서 확인). 원본 응답을 `data/raw/dart/`에 캐시해서 중복 호출을 막는다.

| 용도 | 엔드포인트 | 비고 |
|---|---|---|
| 고유번호 목록 | `corpCode.xml` | ZIP 안의 XML. 회사명 ↔ `corp_code` ↔ 종목코드 매핑. 로컬 DB에 적재 후 재사용 |
| 기업개황 | `company.json` | 대표자, 설립일, 업종코드, 주소, 홈페이지 |
| 공시검색 | `list.json` | `corp_code`, 기간, 공시유형(`pblntf_ty`)으로 조회. 사업보고서 접수번호 찾기와 최근 공시 목록에 사용 |
| 단일회사 전체 재무제표 | `fnlttSinglAcntAll.json` | `bsns_year`, `reprt_code`(11011=사업보고서), `fs_div`(CFS=연결, OFS=별도) |
| 공시서류 원본 | `document.xml` | `rcept_no`로 조회. ZIP 안의 DART 전용 XML. 사업보고서 본문 RAG에 사용 |

### 응답 상태코드 (`status`, 공식 개발가이드 확인)
000 정상 · 010 미등록 키 · 011 사용 불가 키 · 012 허용되지 않은 IP · **013 조회 데이터 없음** · 014 파일 없음 · 020 요청 제한 초과(일반적으로 일 20,000건) · 021 조회 회사 수 초과(최대 100) · 100 부적절한 필드 값 · 101 부적절한 접근 · 800 시스템 점검 · 900 정의되지 않은 오류 · 901 계정 개인정보 보유기간 만료.
- 013은 오류가 아니라 빈 결과로 처리하고 **캐시 유효기간 1일**을 둔다. 정상 응답은 영구 캐시, 오류 응답은 캐시하지 않는다.
- `document.xml`/`corpCode.xml`은 오류도 JSON이 아니라 XML(`<result><status>`)로 온다.
- opendart 서버는 중간 인증서를 보내지 않아 certifi 번들만으로는 TLS 검증이 실패한다 → OS 인증서 저장소를 쓰는 `ssl.create_default_context()`를 httpx에 넘긴다(검증은 끄지 않는다).
- httpx INFO 로그는 URL(쿼리스트링의 `crtfc_key`)을 출력하므로 `setup_logging()`이 httpx 로거를 WARNING으로 올린다.

### 구현 팁
- **연결 vs 별도**: 기본은 연결(CFS), 연결이 없으면 별도(OFS)로 대체하고 어느 쪽인지 기록한다.
- **계정과목 매칭**: `account_nm`은 회사마다 표기가 다르다("매출액", "수익(매출액)", "영업수익"). `account_id`(예: `ifrs-full_Revenue`, `dart_OperatingIncomeLoss`, `ifrs-full_ProfitLoss`)를 우선 쓰고, 없으면 이름 후보 목록으로 대체한다. 매칭 규칙은 `db/metrics.py` 한 곳에 모은다.
- **금융업**: `induty_code`(KSIC)가 64·65·66으로 시작하면 금융업. 은행·보험·증권은 손익 구조가 달라 "매출액"이 없다. 합계형 계정(`영업수익`, `순영업수익`)이 있으면 그것을 매출로 쓰고 `revenue_is_proxy=True`로 표시, 없으면 `revenue=None`·`operating_margin=None`·`revenue_label="금융업: 매출 계정 없음"`. 이자수익·보험수익 같은 개별 항목은 회사마다 달라 매출로 쓰지 않는다. 대신 `net_interest_income`(순이자이익)을 채운다(`ifrs-full_InterestRevenueExpense`/`순이자손익`).
  - KB금융지주 실응답(2025): 영업수익·순영업수익 없음, `보험수익`이 id가 다른 계정 2개(`dart_OperatingIncomeInsurance`, `ifrs-full_InsuranceRevenue`), 영업이익은 `ifrs-full_ProfitLossFromOperatingActivities`, "신용손실충당금 반영전 영업이익"(비표준 id)이 따로 있다 → 계정명은 정규화 후 **완전 일치**로만 매칭한다.
  - 삼성생명(2025): 순이자손익 계정 없음(이자수익·이자비용만) → `net_interest_income=None`. 직접 계산하지 않는다.
- **비금융 지주사**: 일반 매출 후보가 없고 `영업수익`만 있으면 그것으로 대체하고 플래그·라벨을 남긴다.
- **순이익**: `net_income`은 총 당기순이익(`ProfitLoss`), `net_income_owners`는 지배기업 소유주 귀속분.
- **비표준 account_id**(`-표준계정코드 미사용-` 등)는 id 매칭에서 제외하고 계정명 매칭으로 넘긴다.
- **사업보고서 본문**: "II. 사업의 내용"이 핵심이다. 리스크는 표준 섹션이 따로 있지 않으므로 사업의 내용, 위험관리 및 파생거래, 우발부채, 경영진단 및 분석의견(MD&A) 등 여러 섹션에 흩어져 있다. 섹션 경로를 메타데이터로 남긴다.
- **비상장사**: 외부감사 대상이면 감사보고서만 있을 수 있다. 사업보고서가 없으면 `data_availability.report = False`.

## 2. 네이버 검색 API: 뉴스

- **네이버 검색 API는 NAVER API HUB로 이관되었다.** 예전 `openapi.naver.com`(`X-Naver-Client-Id`/`X-Naver-Client-Secret`)은 같은 키로 `401 errorCode 024`(인증 실패)가 난다.
- 엔드포인트: `https://naverapihub.apigw.ntruss.com/search/v1/news`
- 인증: 헤더 `X-NCP-APIGW-API-KEY-ID`(Client ID), `X-NCP-APIGW-API-KEY`(Client Secret). 키는 `.env`의 `NAVER_CLIENT_ID`/`NAVER_CLIENT_SECRET`
- 파라미터와 응답 필드는 기존과 같다: `query`, `display`, `start`, `sort`(`sim` 정확도 / `date` 최신순) → `lastBuildDate, total, start, display, items[{title, originallink, link, description, pubDate}]`

### 실제 응답으로 확인한 사양 (2026-12-11)
- 한도: `display` 1~100, `start` 1~1000. 벗어나면 `400`(`SE02` display, `SE03` start, `SE04` sort 오류). 인증 실패는 `401`(`024`).
- `Content-Type`이 `text/plain;charset=UTF-8`이다 → 클라이언트는 content-type에 의존하지 말고 본문을 JSON으로 직접 파싱한다.
- `pubDate`는 RFC 822 형식(`Fri, 11 Dec 2026 12:39:00 +0900`). `title`·`description` 모두 `<b>`(검색어 강조) 태그와 `&quot;` 같은 엔티티가 섞여 있다(샘플 100건 모두 `<b>` 포함).
- `originallink`(매체 원문 URL)는 표본 600건 모두 채워져 있었고, `link`(네이버 뉴스 URL)와 같은 경우도 많다. `originallink`에 `?input=…` 같은 추적 파라미터가 붙기도 한다.
- **기간 커버리지가 짧다.** `sort=date`로 1,000번째 기사까지 내려가도 삼성전자는 약 하루, 이마트는 약 4일, 신한지주는 약 10일 전까지다. 회사명 하나로는 `NEWS_LOOKBACK_DAYS`(60~90일)를 채울 수 없다. 이슈가 많은 대기업일수록 짧다.
- 제외 연산자(`삼성전자 -코스피`)는 기대대로 동작하지 않았다(결과가 오히려 시황 기사로 채워짐). 서버 쪽 제외 필터에 기대지 않는다.
- 주제어를 붙인 쿼리(`삼성전자 노조`, `삼성전자 투자` 등)는 시황 기사 비율이 낮고 다른 시기의 기사를 가져온다.
- 회사명 하나로 받은 기사 중 시황·주가 기사가 많다(삼성전자 최신순 100건 중 제목 26건, 신한지주 45건이 시황 패턴). 신한지주는 제목·요약에 "신한지주"가 없는 기사가 40%였다(기사는 "신한금융지주"·"신한금융"으로 쓴다).

### 사용 원칙
- **저장·사용 범위**: title, description, link, originallink, pubDate만. 기사 본문 크롤링 금지. `data/raw/news/` 캐시에도 이 5개 필드만 남긴다.
- **검색 전략**: `"{회사명}"`(최신순 2페이지 + 정확도순 1페이지) + `"{회사명} {주제어}"`(실적·투자·인수·신사업·채용·노조·소송·규제·사고, **정확도순** 1페이지). 회사당 약 12회 호출. 주제어 검색을 최신순에서 정확도순으로 바꾸자 삼성전자 커버 기간이 4일 → 30일로 늘었고(신한지주 59일 유지, 이마트 57일 유지), 결과의 `NewsDigest.news_from/news_to/covered_days`로 실제 기간을 노출한다. 기간 필터는 수집 후 `NEWS_LOOKBACK_DAYS`로 적용하고, 실제로 커버한 기간을 로그로 남긴다.
- **회사명 필터**: 제목·요약에 허용 이름이 하나는 있어야 한다. 허용 이름 = DART 정식명(`corp_name`, `(주)` 제거) + `stock_name`(기업개황) + 사용자가 입력한 검색어(+ 추가 별칭) + 접미사 제거형(`…지주회사`→`…지주`→`…`, 3글자 이상). 예: KB금융지주 → "KB금융", 신한지주(정식명 `신한금융지주회사`) → "신한금융지주"·"신한금융". 신한지주 기사 통과율이 43%→96%로 올랐다.
- **노이즈 제거**: 같은 사건 중복(같은 `originallink` 또는 제목 유사도 ≥ 85), 주가 시황 패턴("특징주", "신고가", "목표주가" 등), 회사명 없는 기사.
- **캐시**: 같은 쿼리는 하루 동안 `data/raw/news/{날짜}/`에 캐시.

## 3. 고용24 (P2, 선택)

- 직무별 요구 역량 트렌드 통계용. 개별 공고를 브리프 입력으로 쓰지는 않는다.
- 오픈API 신청과 사양은 고용24 공식 사이트에서 확인한다.

## 4. 사용자 입력

| 데이터 | 형식 | 저장 위치 |
|---|---|---|
| 채용 공고 | 붙여넣은 텍스트 | 브리프 JSON 안 |
| 이력서 | 텍스트 / PDF (pypdf로 텍스트 추출) | `data/user/resume.*` |
| 경험 DB | JSON (`list[Experience]`) | `data/user/experiences.json` |
| 자소서 초안·면접 답변 | 텍스트 | `data/user/drafts/` |

`data/user/`는 git에 올리지 않는다.
