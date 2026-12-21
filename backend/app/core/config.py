import re
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# Ollama の keep_alive に渡せる値：整数の秒数（-1 は無期限）か、Go の時間表記（例: 30m、1h30m、-1m）。
_KEEP_ALIVE_PATTERN = re.compile(r"-?\d+|-?(?:\d+(?:\.\d+)?(?:h|m|s|ms))+")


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
    # アプリのログの出力レベル（DEBUG / INFO / WARNING / ERROR）。
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    PROJECT_NAME: str = "公文書自動フォルダ分けAPI"
    API_V1_STR: str = "/api/v1"

    # OCR エンジンの選択: "azure"（Private Endpoint 経由の Document Intelligence）/
    # "local"（ocr-local コンテナの YomiToku・Tesseract）/ "fake"（開発・テスト専用）。
    OCR_ENGINE: str = "azure"
    # ローカル OCR サービス（ocr-local）の URL と待ち時間（秒）。待ち時間は PROCESS_TIMEOUT_SEC より短くする。
    OCR_LOCAL_URL: str = "http://localhost:8090"
    OCR_LOCAL_TIMEOUT_SEC: float = Field(default=240, gt=0)

    AZURE_DOC_INTELLIGENCE_ENDPOINT: str = ""
    AZURE_DOC_INTELLIGENCE_KEY: str = ""

    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "qwen2.5:7b-instruct-q4_K_M"
    # 解析ワーカーの同時実行数（= Ollama への同時リクエスト数）。CPU 構成は 1 を推奨。
    OLLAMA_MAX_CONCURRENCY: int = Field(default=1, ge=1, le=4)
    # Ollama の文脈長（トークン数）。毎回指定する。指定しないと Ollama の既定の文脈長を
    # 超えた入力が警告なしに切り捨てられる。
    OLLAMA_NUM_CTX: int = Field(default=4096, ge=512, le=131072)
    # モデルをメモリに置いておく時間。"30m" のような時間表記か、秒数の整数（-1 は無期限）。
    # 1組織に1台の専用構成のため、既定は無期限（-1）。モデルがメモリから外れると、次の1件目で
    # 読み込みが入り、CPU 構成では Ollama の応答が2分を超えることがある（V-06 の実測）。
    OLLAMA_KEEP_ALIVE: str = "-1"
    # Ollama への1回の問い合わせの待ち時間（秒）。モデルの読み込みを含めても収まるようにし、
    # PROCESS_TIMEOUT_SEC から OCR の時間を引いた残りより短くする。
    OLLAMA_TIMEOUT_SEC: float = Field(default=180, gt=0)
    # 起動時に裏でモデルを読み込んでおく（1件目の解析で読み込みを待たないため）。
    OLLAMA_WARMUP_ON_STARTUP: bool = True
    # 1件あたりの解析時間の上限（秒）。超えたら FAILED にする。
    PROCESS_TIMEOUT_SEC: int = Field(default=300, ge=1)
    # 導入時に GPU を検出して GPU 構成（compose.gpu.yml）で起動したか。install.sh が設定し、画面に表示する。
    GPU_ENABLED: bool = False
    # SLM の出力形式。"schema"：JSON Schema を渡す structured outputs（文書種別を enum で縛る）／
    # "json"：JSON モードだけ（比較用）。
    OLLAMA_OUTPUT_FORMAT: Literal["schema", "json"] = "schema"
    # SLM に抽出させる項目。"rules"：発行日と文書番号は正規表現で取り、SLM には文書種別・差出人・宛先の
    # 3項目だけを出させる（出力時間を削る）／"full"：5項目すべてを SLM に出させ、正規表現の値と突き合わせる。
    SLM_FIELDS_MODE: Literal["rules", "full"] = "rules"
    # SLM に渡す OCR テキストの冒頭と末尾の文字数。公文書は冒頭に番号・日付・宛先・差出人が、
    # 契約書は末尾に締結日と当事者があるため、両方を渡す。合計以下の長さなら全文を渡す。
    OCR_HEAD_CHARS: int = Field(default=600, ge=100, le=8000)
    OCR_TAIL_CHARS: int = Field(default=300, ge=0, le=8000)

    STORAGE_BASE_DIR: str = "./storage"
    CONFIDENCE_THRESHOLD: float = 0.85

    DATABASE_URL: str = "sqlite:///./storage/secudoc.db"

    @field_validator("OLLAMA_KEEP_ALIVE")
    @classmethod
    def _check_keep_alive(cls, value: str) -> str:
        """Ollama が受け付ける形式（"30m"・"1h30m" などの時間表記、または整数の秒数）か確認する。"""
        text = value.strip()
        if not _KEEP_ALIVE_PATTERN.fullmatch(text):
            raise ValueError('OLLAMA_KEEP_ALIVE は "30m" のような時間表記か、秒数の整数で指定してください。')
        return text

    # アップロード1件あたりのサイズ上限（MB）。既定 20MB。
    MAX_UPLOAD_MB: int = Field(default=20, ge=1)
    # 承認した PDF のプロパティ（文書情報）にメタデータを書き込むか。
    WRITE_PDF_METADATA: bool = True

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
