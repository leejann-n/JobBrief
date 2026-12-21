# 데모 데이터

읽기 전용 데모(`DEMO_MODE=true`)가 보여 주는 **저장된 가상 예시**입니다. 앱은 이 폴더만 읽고, 아무것도 쓰지 않으며, 외부 API를 호출하지 않습니다.

## 모두 가상입니다

- **공고**: `tests/fixtures/postings/posting_a.txt`(삼성전자를 대상으로 만든 가상 공고)와 `posting_b.txt`(가상 회사 "가상식품(주)"). 실제 채용 공고가 아닙니다.
- **이력서·경험**: 가상 인물 "홍가상"의 가짜 경험 6개(`experiences.json`). 실존 인물이 아닙니다.
- **자소서 초안**(`inputs/draft_q2.txt`)과 **면접 답변**(`inputs/answer_iq-01.txt`, 첫 줄에 "가상 답변(데모용)" 표시)은 가상 이력서에 맞춰 쓴 가짜 글입니다.
- **기업 정보**(개황·재무·공시 목록·사업보고서 인용)는 DART 공개 자료에서 가져왔습니다. 삼성전자 브리프에만 있고, 가상식품은 DART에 없는 회사라 "데이터 없음" 화면을 보여 줍니다.
- 화면 속 분석·질문·첨삭 문장은 LLM(`claude-sonnet-5-5`)이 만든 것이라 틀릴 수 있습니다.

## 구성

| 경로 | 내용 |
|---|---|
| `briefs/삼성전자-반도체-공정-데이터-분석-신입-20261221.json` | 브리프(posting_a). 앱이 처음 열 때 이 브리프를 보여 줍니다 |
| `briefs/가상식품-브랜드-마케팅-담당자-20261221.json` | 브리프(posting_b, 데이터 없음 경로) |
| `documents/…삼성전자….documents.json` | 서류 준비(문항 해석·소재 추천·개요) |
| `documents/…삼성전자….review-q2.json` | 첨삭 1건(문항 q2, 초안 `inputs/draft_q2.txt`) |
| `interview/…삼성전자….interview.json` | 예상 면접 질문 15개(세트 `f466e26fe0bb`) |
| `interview/…삼성전자….answer-iq-01.f466e26fe0bb.json` | 답변 피드백 1건(질문 iq-01, 답변 `inputs/answer_iq-01.txt`) |
| `experiences.json` | 가상 경험 DB |

파일 이름 끝의 `20261221`과 화면에 보이는 날짜는 실제 생성일(2026-12-21)입니다.

## 이 파일들의 조건

- 사업보고서 인용 조각(`snippet`)은 **조각당 200자 이하**입니다. 저장 단계에서 청크 앞부분을 200자로 잘라서 낱말 중간에서 끊길 수 있고, 화면이 다듬어 보여 줍니다.
- 뉴스에서 나온 인용·주제는 없습니다.
- 경로·키·이메일·전화번호·검색 서비스 흔적, 스키마 오류, 질문 세트 불일치는 `tests/test_demo_data.py`가 모두 검사합니다.

## 만든 방법

2026-12-21에 현재 코드와 프롬프트로 생성했습니다. 브리프 2개, 서류 준비, 예상 질문, 첨삭 1건, 답변 피드백 1건입니다.

```bash
uv run python scripts/make_brief.py --posting tests/fixtures/postings/posting_b.txt
uv run python scripts/make_brief.py --posting tests/fixtures/postings/posting_a.txt
uv run python scripts/documents.py --brief <삼성전자 브리프 ID>
uv run python scripts/interview.py --brief <삼성전자 브리프 ID>
uv run python scripts/documents.py --brief <삼성전자 브리프 ID> --review data/demo/inputs/draft_q2.txt --question q2
uv run python scripts/interview.py --brief <삼성전자 브리프 ID> --answer data/demo/inputs/answer_iq-01.txt --question iq-01
uv run python scripts/build_demo_data.py --brief <삼성전자 브리프 ID> --brief <가상식품 브리프 ID>
```

마지막 명령이 결과를 이 폴더로 옮기면서 인용 길이와 위험 패턴을 검사합니다. 다시 만들면 LLM 비용이 듭니다(2026-12-21 실측: 이 결과를 만든 호출 합계 약 $0.65).
