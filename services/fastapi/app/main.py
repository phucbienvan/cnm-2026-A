from fastapi import Depends, FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.base import get_db
from app.routes.chat import router as chat_router
from app.routes.document import router as document_router
from app.routes.user import router as user_router

app = FastAPI(title="CNM FastAPI Class A")
app.include_router(user_router)
app.include_router(document_router)
app.include_router(chat_router)


@app.get("/health")
def health(db: Session = Depends(get_db)) -> dict[str, str]:
    db.execute(select(1))

    return {
        "msg": "database connected"
    }
