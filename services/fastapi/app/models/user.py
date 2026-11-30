from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class User(Base):
    __tablename__="users"

    user_id:Mapped[int]=mapped_column(primary_key=True, autoincrement =True)
    full_name: Mapped[str] = mapped_column(String(50), unique = True, nullable = False)
    email: Mapped[str] = mapped_column(String(100), unique = True, nullable = False)
    hashed_password : Mapped[str] = mapped_column(String(255), unique = True, nullable = False)


