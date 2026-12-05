import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.engine import URL, make_url


def get_database_url() -> URL:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    database_url = os.environ.get("DATABASE_URL")
    if not database_url or not database_url.strip():
        raise RuntimeError("Set DATABASE_URL in the environment or backend\\.env.")
    url = make_url(database_url)
    if url.drivername not in ("postgresql", "postgresql+psycopg"):
        raise ValueError("DATABASE_URL must use postgresql:// or postgresql+psycopg://.")
    return url.set(drivername="postgresql+psycopg")
