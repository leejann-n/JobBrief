# Claude Code 사용 가이드 — JobBrief

이 폴더의 파일은 **사람이 Claude Code에 붙여넣는 작업 지시서**다. Phase 하나당 파일 하나.

## 첫날 준비 (10분)

1. 이 폴더 전체(`jobbrief/`)를 원하는 위치에 두고 git 초기화
   ```bash
   cd jobbrief && git init && git add . && git commit -m "chore: project docs and scaffold"
   ```
2. API 키 발급
   - OpenDART: https://opendart.fss.or.kr → 인증키 신청 (보통 바로 발급)
   - 네이버 개발자센터: https://developers.naver.com → 애플리케이션 등록 → 검색 API
   - Anthropic API 키
3. `cp .env.example .env` 후 키 입력
4. uv 설치 확인: `uv --version`
5. 저장소 루트에서 `claude` 실행

## Phase 진행 루틴

```
1) /clear                      ← 이전 Phase 대화 정리 (CLAUDE.md는 자동으로 다시 읽힘)
2) Plan Mode로 전환 (Shift+Tab 두 번)
3) phase-XX 파일 내용을 통째로 붙여넣기
4) Claude가 제시한 계획 검토 → 수정 요청 또는 승인
5) 구현 진행. 중간중간 diff 확인
6) 완료 조건 체크리스트를 직접 확인 (테스트 실행, 스크립트 실행)
7) git commit (Phase 단위로)
```

## 잘 쓰는 팁

- **한 번에 한 Phase만.** 여러 Phase를 한꺼번에 시키면 품질이 떨어지고 검토가 어려워진다.
- **계획 단계에서 많이 고쳐라.** 코드가 나온 뒤에 방향을 바꾸는 것보다 훨씬 싸다.
- **실제 데이터로 확인해라.** 테스트가 통과해도 `scripts/`로 삼성전자, KB금융 같은 실제 회사를 한 번씩 돌려 결과를 눈으로 본다.
- **막히면 범위를 좁혀라.** "DART XML 파싱이 안 돼" 대신 "data/raw/dart/document/xxx.xml의 SECTION-2 아래 TITLE을 추출하는 함수만 만들어줘".
- **배운 것을 CLAUDE.md에 남겨라.** 같은 실수를 반복하면 "# 이런 경우엔 ~하지 말 것"처럼 CLAUDE.md에 한 줄 추가한다. (Claude Code에서 `#`으로 시작하는 메시지를 쓰면 메모리에 추가할 수 있다.)
- **비용 관리.** 임베딩은 로컬 모델이 기본이라 무료다. LLM 호출이 많은 Phase 5 이후에는 FakeLLM으로 먼저 흐름을 검증하고 실제 호출은 마지막에 한다.

## 보조 프롬프트 (언제든 사용)

### 코드 리뷰
```
지금까지 이 Phase에서 바꾼 파일을 리뷰해줘. CLAUDE.md의 규칙(특히 6장 데이터·윤리 규칙)을 어긴 곳, 테스트가 없는 공개 함수, 예외 처리가 빠진 외부 호출, 하드코딩된 프롬프트를 찾아서 목록으로 보여줘. 고치기 전에 먼저 목록만.
```

### 디버깅
```
[에러 메시지 붙여넣기]
원인 가설을 2~3개 세우고, 각각을 확인할 가장 작은 실험부터 해줘. 확인 전에 코드를 크게 고치지 마.
```

### 문서 동기화
```
현재 코드와 docs/ARCHITECTURE.md, docs/ROADMAP.md, README.md가 어긋난 곳을 찾아서 문서를 코드에 맞게 고쳐줘.
```

### Phase 마무리
```
이 Phase의 완료 조건을 하나씩 직접 확인해줘(테스트, 스크립트 실행 포함). 통과/실패를 표로 보여주고, ROADMAP 체크박스를 갱신하고, 커밋 메시지를 제안해줘.
```
