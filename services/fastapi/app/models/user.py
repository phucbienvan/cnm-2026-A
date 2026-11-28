from sqlalchemy import Column, Integer, String, DateTime
from sqlalchemy.sql import func
from app.db.base import Base

class User(Base) :
    __tablename__ = "users"
    
    id = Column(Integer, primary_key = True, index = True, autoincrement = True)
    name = Column(String(100), nullable = False)
    email = Column(String(255), unique=True, index=True, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    