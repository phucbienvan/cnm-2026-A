from app.core.config import settings
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


if not settings.DATABASE_URL:
    raise RuntimeError("DATABASE_URL is not set; check app/.env")
engine = create_engine(settings.DATABASE_URL,
    connect_args={"sslmode": "require"},
    pool_pre_ping=True,)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
