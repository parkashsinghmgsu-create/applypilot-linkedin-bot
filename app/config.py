from __future__ import annotations

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    gemini_api_key: str = ""
    gemini_model: str = "gemini-4-hydrogen"
    host: str = "0.0.0.0"
    port: int = 8000
    headless: bool = False
    auto_resume_on_boot: bool = True

    # Access Control (Super Admin)
    super_admin_email: str = "ravirko@gmail.com"
    super_admin_password: str = ""
    session_ttl_hours: int = 168

    base_dir: Path = Path(__file__).resolve().parent.parent
    data_dir: Path = Path(__file__).resolve().parent.parent / "data"
    db_path: Path = Path(__file__).resolve().parent.parent / "data" / "app.db"
    browser_profile_dir: Path = (
        Path(__file__).resolve().parent.parent / "data" / "browser_profile"
    )
    resumes_dir: Path = Path(__file__).resolve().parent.parent / "data" / "resumes"


def get_settings() -> Settings:
    settings = Settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.browser_profile_dir.mkdir(parents=True, exist_ok=True)
    settings.resumes_dir.mkdir(parents=True, exist_ok=True)
    return settings
