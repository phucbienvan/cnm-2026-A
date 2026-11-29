import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")
load_dotenv()

class Setting:
    DATABASE_URL : str = os.getenv("DATABASE_URL")

settings = Setting()
