from logging.config import fileConfig
from sqlalchemy import create_engine, pool
from alembic import context

from app.config import get_database_url

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

url = get_database_url()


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
