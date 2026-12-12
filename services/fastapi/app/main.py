from fastapi import FastAPI
from app.routes.user import router as user_router
from app.routes.document import router as document_router
from app.routes.chat import router as chat_router

from app.db.base import engine
from app.db.base import get_db
from sqlalchemy import text

app = FastAPI(title="CNM FastAPI Class A")
# Gắn 3 route api vào
app.include_router(user_router)
app.include_router(document_router)
app.include_router(chat_router)


@app.get("/health")
def health() -> dict[str, str]:
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))

    return {
        "msg": "database connected"
    }