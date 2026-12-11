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

### 구현 팁
- **연결 vs 별도**: 기본은 연결(CFS), 연결이 없으면 별도(OFS)로 대체하고 어느 쪽인지 기록한다.
- **계정과목 매칭**: `account_nm`은 회사마다 표기가 다르다("매출액", "수익(매출액)", "영업수익"). `account_id`(예: `ifrs-full_Revenue`, `dart_OperatingIncomeLoss`, `ifrs-full_ProfitLoss`)를 우선 쓰고, 없으면 이름 후보 목록으로 대체한다. 매칭 규칙은 `db/metrics.py` 한 곳에 모은다.
- **금융업**: 은행·보험·증권은 손익 구조가 달라 "매출액"이 없을 수 있다. 이 경우 영업수익 등 대체 계정을 쓰고 화면에 표시한다.
- **사업보고서 본문**: "II. 사업의 내용"이 핵심이다. 리스크는 표준 섹션이 따로 있지 않으므로 사업의 내용, 위험관리 및 파생거래, 우발부채, 경영진단 및 분석의견(MD&A) 등 여러 섹션에 흩어져 있다. 섹션 경로를 메타데이터로 남긴다.
- **비상장사**: 외부감사 대상이면 감사보고서만 있을 수 있다. 사업보고서가 없으면 `data_availability.report = False`.

## 2. 네이버 검색 API: 뉴스

- 문서: https://developers.naver.com (검색 > 뉴스)
- 인증: 헤더 `X-Naver-Client-Id`, `X-Naver-Client-Secret`
- 엔드포인트: `https://openapi.naver.com/v1/search/news.json`
- 주요 파라미터: `query`, `display`, `start`, `sort`(`sim` 정확도 / `date` 최신순)
- 응답 필드: `title`, `originallink`, `link`, `description`, `pubDate` (title/description에 `<b>` 태그와 HTML 엔티티가 섞여 있어 정제 필요)

### 사용 원칙
- **저장·사용 범위**: title, description, link, pubDate만. 기사 본문 크롤링 금지.
- **검색 전략**: `"{회사명}"`(정확도순 + 최신순 각각) + 필요 시 `"{회사명} {직무 키워드}"`. 최근 `NEWS_LOOKBACK_DAYS`일 필터.
- **노이즈 제거**: 같은 사건 중복(제목 유사도), 주가 시황 기사("특징주", "52주 신고가" 등 패턴), 동명 회사 기사.
- **캐시**: 같은 쿼리는 하루 동안 `data/raw/news/`에 캐시.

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
