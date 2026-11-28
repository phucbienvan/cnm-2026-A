from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.core.config import settings

engine = create_engine(settings.DATABASE_URL)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

#Tạo base để các model kế thừa
class Base(DeprecationWarning):pass
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
