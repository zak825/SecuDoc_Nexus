from pydantic import Field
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
    # 解析ワーカーの同時実行数（= Ollama への同時リクエスト数）。CPU 構成は 1 を推奨。
    OLLAMA_MAX_CONCURRENCY: int = Field(default=1, ge=1, le=4)
    # 1件あたりの解析時間の上限（秒）。超えたら FAILED にする。
    PROCESS_TIMEOUT_SEC: int = Field(default=300, ge=1)

    STORAGE_BASE_DIR: str = "./storage"
    CONFIDENCE_THRESHOLD: float = 0.85

    DATABASE_URL: str = "sqlite:///./storage/secudoc.db"

    # アップロード1件あたりのサイズ上限（MB）。既定 20MB。
    MAX_UPLOAD_MB: int = Field(default=20, ge=1)

    # --- 認証 ---
    # JWT の署名鍵。本番では必ず長いランダム値を設定する（空だと起動時にエラー）。
    # 開発・テストで空のときは、プロセスごとに使い捨ての鍵を自動生成する。
    JWT_SECRET: str = ""
    # ログインの有効期限（分）。既定 8 時間。リフレッシュトークンは作らない。
    JWT_EXPIRE_MINUTES: int = 480
    # Cookie の Secure 属性。HTTPS でない開発環境だけ false にする。
    COOKIE_SECURE: bool = True
    # この回数続けてログインに失敗したら LOGIN_LOCK_MINUTES 分ロックする。
    LOGIN_MAX_FAILURES: int = 5
    LOGIN_LOCK_MINUTES: int = 15


settings = Settings()
