from logging.config import fileConfig
import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, pool
from sqlalchemy.engine import make_url
from alembic import context

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
database_url = os.environ.get("DATABASE_URL")
if not database_url or not database_url.strip():
    raise RuntimeError("Set DATABASE_URL in the environment or backend\\.env.")

url = make_url(database_url)
if url.drivername not in ("postgresql", "postgresql+psycopg"):
    raise ValueError("DATABASE_URL must use postgresql:// or postgresql+psycopg://.")
url = url.set(drivername="postgresql+psycopg")


def run_migrations_offline() -> None:
    """Generate migration SQL without connecting to PostgreSQL."""
    context.configure(
        url=url,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Execute migrations through a short-lived PostgreSQL connection."""
    connectable = create_engine(
        url, poolclass=pool.NullPool, connect_args={"connect_timeout": 10}
    )
    try:
        with connectable.connect() as connection:
            context.configure(connection=connection)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
