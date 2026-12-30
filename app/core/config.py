from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    PROJECT_NAME: str = "Translation-Linkage Service"
    APP_ENV: str = "development"
    # The official book list. The API loads it into memory at startup, so
    # updating the list means editing this file and redeploying.
    BOOKS_CSV: Path = Path(__file__).resolve().parents[2] / "data" / "books.csv"
    # Postgres, kept for alembic and for later features that write data (user
    # ratings and reports). The API does not connect to it yet.
    DATABASE_URL: str = "postgresql+psycopg2://postgres:postgres@localhost:5432/trans_resolver"
    # Comma-separated browser origins allowed to call the API (the static
    # frontend). Defaults to the Vite dev server; set the real site in prod.
    CORS_ORIGINS: str = "http://localhost:5173"

    # --- Sheet → Postgres pipeline (app/pipeline) ---
    # Comma-separated CSV export URLs of the public sheet's tabs. Set in .env,
    # never in code: the repo is public.
    SHEET_CSV_URLS: str = ""
    # Jobs a worker run claims at most, and the spending cap per run (USD).
    PIPELINE_BATCH_SIZE: int = 20
    PIPELINE_MAX_USD_PER_RUN: float = 5.0
    # A failed job is retried this many times in total before it is marked failed.
    PIPELINE_MAX_ATTEMPTS: int = 3
    # Sent to public APIs (Open Library asks clients to identify themselves).
    PIPELINE_HTTP_USER_AGENT: str = "TransResolver/0.1"
    # Separate Postgres database for the pipeline tests; they are skipped when unset.
    TEST_DATABASE_URL: str = ""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    @property
    def is_production(self) -> bool:
        return self.APP_ENV == "production"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def sheet_csv_url_list(self) -> list[str]:
        return [u.strip() for u in self.SHEET_CSV_URLS.split(",") if u.strip()]

    @field_validator("DATABASE_URL", "TEST_DATABASE_URL")
    @classmethod
    def _force_psycopg2_driver(cls, v: str) -> str:
        # Render/Heroku hand out postgres:// (or postgresql://) URLs, but
        # SQLAlchemy 2.0 needs an explicit driver. Normalize so deploy works.
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                return "postgresql+psycopg2://" + v[len(prefix) :]
        return v


settings = Settings()
