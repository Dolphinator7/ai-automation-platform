from __future__ import annotations

import os

from pydantic import BaseModel, Field


class Settings(BaseModel):
    app_name: str = "AtlasOps API"
    app_env: str = "development"
    database_url: str = Field(
        default="postgresql://postgres:postgres@localhost:5432/atlasops",
        alias="DATABASE_URL",
    )
    cors_origins: list[str] = ["http://localhost:3000"]
    jwt_secret: str = "change-me-in-production"
    log_level: str = "INFO"

    @classmethod
    def from_env(cls) -> "Settings":
        values = {
            "app_name": os.getenv("APP_NAME", "AtlasOps API"),
            "app_env": os.getenv("APP_ENV", "development"),
            "database_url": os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/atlasops"),
            "cors_origins": os.getenv("CORS_ORIGINS", "http://localhost:3000").split(","),
            "jwt_secret": os.getenv("JWT_SECRET", "change-me-in-production"),
            "log_level": os.getenv("LOG_LEVEL", "INFO"),
        }
        return cls(**values)


settings = Settings.from_env()
