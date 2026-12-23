from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import Column, MetaData, String, Table, engine_from_config, inspect, pool, text

from app.config import settings
from app.database import Base, database_connect_args, sqlalchemy_database_url
from app.models import *  # noqa: F401,F403

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

database_url = sqlalchemy_database_url(settings.database_url)
config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))

target_metadata = Base.metadata


def ensure_version_table_width(connection) -> None:
    version_table = Table(
        "alembic_version",
        MetaData(),
        Column("version_num", String(64), primary_key=True, nullable=False),
    )
    inspector = inspect(connection)
    if not inspector.has_table("alembic_version"):
        version_table.create(connection)
    elif connection.dialect.name == "postgresql":
        columns = inspector.get_columns("alembic_version")
        version_column = next((column for column in columns if column["name"] == "version_num"), None)
        current_length = getattr(version_column["type"], "length", None) if version_column else None
        if current_length is not None and current_length < 64:
            connection.execute(
                text("ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(64)")
            )
    connection.commit()


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        connect_args=database_connect_args(
            settings.database_url,
            settings.database_ssl_root_cert,
        ),
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        ensure_version_table_width(connection)
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
