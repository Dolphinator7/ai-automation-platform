from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


def sqlalchemy_database_url(url: str) -> str:
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def database_connect_args(url: str, ssl_root_cert: str | None = None) -> dict[str, object]:
    if url.startswith("sqlite"):
        if ssl_root_cert:
            raise ValueError("DATABASE_SSL_ROOT_CERT requires a PostgreSQL database.")
        return {"check_same_thread": False}
    if ssl_root_cert:
        return {"sslrootcert": ssl_root_cert}
    return {}


class Base(DeclarativeBase):
    pass


database_url = sqlalchemy_database_url(settings.database_url)
connect_args = database_connect_args(database_url, settings.database_ssl_root_cert)
engine = create_engine(database_url, connect_args=connect_args, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
