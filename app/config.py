"""應用程式設定管理（透過 pydantic-settings 讀取 .env）。"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """集中管理伺服器、LLM 後端切換、資料庫與遊戲預設參數。"""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 伺服器與連線
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    public_base_url: str = ""
    offline_mode: bool = False

    # LLM 後端選擇（可分開指派玩家與探測器／分析器以節省 Gemini 免費額度）
    llm_provider: Literal["gemini", "ollama"] = "ollama"
    analyzer_provider: Literal["gemini", "ollama"] = "ollama"

    # Google Gemini API（預設使用免費額度最寬裕的 3.5 / 3.1 Flash-Lite）
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_analyzer_model: str = "gemini-3.1-flash-lite"

    # Ollama 本地模型（num_ctx=4096 足夠 6 人 5 輪對局且避免吃爆 VRAM）
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen3.5:9b"
    ollama_analyzer_model: str = "qwen3.5:9b"
    ollama_num_ctx: int = 4096
    ollama_keep_alive: str = "30m"
    ollama_auto_warmup: bool = True

    # 資料庫與詞庫路徑
    database_path: str = "data/game.db"
    words_path: str = "data/words.json"

    # 遊戲預設參數
    default_speak_timeout_sec: int = 45
    default_vote_timeout_sec: int = 30
    default_tie_speak_timeout_sec: int = 20
    default_guess_word_timeout_sec: int = 20
    default_ai_min_delay_sec: float = 3.5
    default_ai_max_delay_sec: float = 8.0
    default_max_rounds: int = 5

    @property
    def resolved_database_path(self) -> Path:
        path = Path(self.database_path)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def resolved_words_path(self) -> Path:
        path = Path(self.words_path)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def effective_llm_provider(self) -> Literal["gemini", "ollama"]:
        return "ollama" if self.offline_mode else self.llm_provider

    @property
    def effective_analyzer_provider(self) -> Literal["gemini", "ollama"]:
        return "ollama" if self.offline_mode else self.analyzer_provider


@lru_cache
def get_settings() -> Settings:
    return Settings()
