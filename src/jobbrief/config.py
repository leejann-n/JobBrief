"""애플리케이션 설정. `.env`(UTF-8)에서 값을 읽는다."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """`.env.example`의 모든 키를 담는 설정."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    anthropic_api_key: SecretStr | None = None
    llm_model: str = "claude-sonnet-5-5"
    llm_max_tokens: int = 4096
    # 브리프 그래프 LLM 호출의 추론 강도(low|medium|high|xhigh|max). high는 파라미터를 보내지 않는
    # 기본 동작이다. 서류·면접·judge 클라이언트는 이 값을 읽지 않는다.
    llm_effort_brief: str = "high"
    # 평가 전용(CLAUDE.md 예외, Phase 18): judge 모델을 따로 지정할 때만 쓴다. 비우면 llm_model.
    # 제품 경로(graph·analysis·documents·interview·ui)는 이 값을 읽지 않는다(테스트로 확인).
    judge_llm_model: str | None = None
    # 근거 검증 노드(Phase 18): 리스크 분석 뒤에 인용 청크와 대조해 근거 없는 구간을 지운다.
    # Phase 18 판정 전에는 제품 동작을 바꾸지 않도록 기본 꺼짐.
    verify_risks: bool = False

    embedding_provider: str = "local"
    embedding_model: str = "BAAI/bge-m3"
    openai_api_key: SecretStr | None = None
    embedding_batch_size: int = 16
    embedding_max_seq_length: int = 768  # 이보다 긴 입력은 잘린다(900자 ≈ 320토큰)

    index_chapters: str = "II,IV,XI"  # 색인할 장(로마숫자, 쉼표 구분) 또는 all. II는 항상 포함
    chunk_size: int = 900  # 청크 목표 글자 수
    chunk_overlap: int = 120  # 같은 섹션 안 연속 청크의 겹침 글자 수

    dart_api_key: SecretStr | None = None
    naver_client_id: str | None = None
    naver_client_secret: SecretStr | None = None

    data_dir: Path = Path("./data")
    db_path: Path = Path("./data/processed/jobbrief.db")
    chroma_dir: Path = Path("./data/processed/chroma")

    log_level: str = "INFO"
    news_lookback_days: int = 90  # "요즘 이 회사는"의 DART 공시 조회 기간(일)
    demo_label: bool = False  # 화면에 "가상 공고 · 예시 화면" 표시(데모·스크린샷용)
    # 읽기 전용 데모(DEMO_MODE): `demo_data_dir`의 저장된 예시만 보여 주고, 외부 클라이언트를
    # 만들지 않으며 아무것도 저장하지 않는다. 키가 있어도 쓰지 않는다.
    demo_mode: bool = False
    # 저장소의 data/demo. 작업 디렉터리가 아니라 이 파일 위치 기준이라 배포 환경에서도 같다
    demo_data_dir: Path = Path(__file__).resolve().parents[2] / "data" / "demo"

    @property
    def raw_dir(self) -> Path:
        """API 원본 응답 캐시 디렉터리."""
        return self.data_dir / "raw"

    @property
    def processed_dir(self) -> Path:
        """가공 데이터(DB, 벡터DB) 디렉터리."""
        return self.data_dir / "processed"

    @property
    def user_dir(self) -> Path:
        """사용자 이력서·경험 디렉터리 (개인정보)."""
        return self.data_dir / "user"

    @property
    def eval_dir(self) -> Path:
        """평가 데이터셋 디렉터리."""
        return self.data_dir / "eval"


@lru_cache
def get_settings() -> Settings:
    """캐시된 Settings 인스턴스를 반환한다."""
    return Settings()


def ensure_dirs(settings: Settings) -> None:
    """필요한 데이터 디렉터리가 없으면 생성한다."""
    for path in (
        settings.raw_dir,
        settings.processed_dir,
        settings.user_dir,
        settings.eval_dir,
        settings.db_path.parent,
        settings.chroma_dir,
    ):
        path.mkdir(parents=True, exist_ok=True)
