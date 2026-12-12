import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parents[2]


class Setting:
    # SQLAlchemy URL (postgresql+psycopg://...), used by app/db
    DATABASE_URL: str = os.getenv("DATABASE_URL")


settings = Setting()


@dataclass(frozen=True)
class RagSettings:
    database_url: str  # plain libpq URL for psycopg.connect
    openai_api_key: str | None
    openai_base_url: str | None
    organization_id: str | None
    project_id: str | None
    openai_model: str
    openai_embedding_model: str
    embedding_dimensions: int
    max_upload_mb: int
    upload_dir: Path
    search_limit: int
    min_similarity: float


@lru_cache(maxsize=1)
def get_settings() -> RagSettings:
    database_url = (settings.DATABASE_URL or "").replace("postgresql+psycopg://", "postgresql://", 1)
    upload_dir = Path(os.getenv("UPLOAD_DIR", str(BASE_DIR / "storage" / "uploads")))
    upload_dir.mkdir(parents=True, exist_ok=True)
    return RagSettings(
        database_url=database_url,
        openai_api_key=os.getenv("OPENAI_API_KEY"),
        openai_base_url=os.getenv("OPENAI_BASE_URL") or None,
        organization_id=os.getenv("ORGANIZATION_ID") or None,
        project_id=os.getenv("PROJECT_ID") or None,
        openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        openai_embedding_model=os.getenv("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small"),
        embedding_dimensions=int(os.getenv("EMBEDDING_DIMENSIONS", "1536")),
        max_upload_mb=int(os.getenv("MAX_UPLOAD_MB", "20")),
        upload_dir=upload_dir,
        search_limit=int(os.getenv("SEARCH_LIMIT", "5")),
        min_similarity=float(os.getenv("MIN_SIMILARITY", "0.3")),
    )
