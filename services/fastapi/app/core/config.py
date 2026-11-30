import os
from pathlib import Path
from dotenv import load_dotenv

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(dotenv_path=ENV_PATH)

class Setting:
    DATABASE_URL: str | None = os.getenv("DATABASE_URL")

settings = Setting()
