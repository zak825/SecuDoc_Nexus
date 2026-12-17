from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """ローカル OCR サービスの設定（環境変数から読む）。"""

    model_config = SettingsConfigDict(env_prefix="OCR_LOCAL_", case_sensitive=False, extra="ignore")

    # yomitoku（精度重視・非商用ライセンス）/ tesseract（軽量・Apache 2.0）
    ENGINE: Literal["yomitoku", "tesseract"] = "yomitoku"
    # cpu / cuda（GPU 構成では install.sh が cuda にする）
    DEVICE: Literal["cpu", "cuda"] = "cpu"
    # PDF を画像にするときの解像度。高いほど精度は上がるが遅く、メモリを使う。
    PDF_DPI: int = Field(default=200, ge=72, le=400)
    # 1文書あたりの最大ページ数（超えた分は読まない）。
    MAX_PAGES: int = Field(default=20, ge=1, le=200)
    # 受け付けるファイルの最大サイズ（MB）。バックエンドの MAX_UPLOAD_MB 以上にする。
    MAX_UPLOAD_MB: int = Field(default=25, ge=1)
    # Tesseract の言語。
    TESSERACT_LANG: str = "jpn"
    # YomiToku の重みを置いたディレクトリ（イメージでは /opt/models/yomitoku）。空なら Hub から取得する（開発用）。
    MODEL_DIR: str = ""
    # YomiToku の結果を並べる順序。top_to_bottom：上から下（公文書向け。既定）/ yomitoku：YomiToku の読み順（段組み向け）。
    READING_ORDER: Literal["top_to_bottom", "yomitoku"] = "top_to_bottom"


settings = Settings()
