from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """環境変数から読み込むアプリケーション設定。秘密情報はコードに書かない。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # 実行環境（development / test / production）。production では開発専用機能を無効にする。
    APP_ENV: str = "development"

    PROJECT_NAME: str = "公文書自動フォルダ分けAPI"
    API_V1_STR: str = "/api/v1"

    # OCR エンジンの選択: "azure" / "fake"（開発・テスト専用）/ "local"（Phase 2 で実装）。
    OCR_ENGINE: str = "azure"

    AZURE_DOC_INTELLIGENCE_ENDPOINT: str = ""
    AZURE_DOC_INTELLIGENCE_KEY: str = ""

    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "llama3:8b-instruct-q4_K_M"

    STORAGE_BASE_DIR: str = "./storage"
    CONFIDENCE_THRESHOLD: float = 0.85

    DATABASE_URL: str = "sqlite:///./storage/secudoc.db"

    # アップロード1件あたりのサイズ上限（バイト）。既定 20MB。
    MAX_UPLOAD_BYTES: int = 20 * 1024 * 1024


settings = Settings()
