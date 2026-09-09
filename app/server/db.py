"""Database initialization and session management."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import fastapi_mongo_base.sql as sql_models
import fastapi_mongo_base.sql.models as sql_base_models
import fastapi_mongo_base.sql.session as sql_session
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from apps.transaction import models as transaction_models
from server.config import Settings

__all__ = ["transaction_models"]


# Neon-optimized database engine configuration
def create_database_engine() -> AsyncEngine:
    """Create database engine with environment-specific optimizations."""
    settings = Settings()

    # Base configuration
    engine_config = {
        "future": True,
        "echo": False,
    }

    # Add Neon-specific optimizations if using Neon
    if settings.is_neon_database:
        engine_config.update({
            "pool_size": settings.DB_POOL_SIZE,
            "max_overflow": settings.DB_MAX_OVERFLOW,
            "pool_timeout": settings.DB_POOL_TIMEOUT,
            "pool_pre_ping": True,
            "pool_recycle": settings.DB_POOL_RECYCLE,
            "connect_args": {
                "server_settings": {
                    "jit": "off",  # Disable JIT for serverless
                    "statement_timeout": str(settings.DB_STATEMENT_TIMEOUT),
                }
            },
        })
    else:
        # Default configuration for other databases
        engine_config.update({
            "pool_size": 1,
            "max_overflow": 20,
            "pool_timeout": 30,
        })

    return create_async_engine(Settings.DATABASE_URL, **engine_config)


engine: AsyncEngine = create_database_engine()
async_session: sessionmaker[AsyncSession] = sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)
sql_models.async_session = async_session
sql_session.async_session = async_session
sql_base_models.async_session = async_session


@asynccontextmanager
async def get_db_session() -> AsyncGenerator[AsyncSession]:
    """Get database session."""
    async with async_session() as session:
        yield session


async def init_sql_db(engine: AsyncEngine = engine) -> AsyncEngine:
    """Initialize SQL database."""
    declarative_base: DeclarativeBase = sql_models.BaseEntity
    async with engine.begin() as conn:
        await conn.run_sync(declarative_base.metadata.create_all)

    return engine


async def init_mongo_db(settings: Settings | None = None) -> object:
    """Initialize MongoDB database."""
    from fastapi_mongo_base.core import db

    if settings is None:
        settings = Settings()
    return await db.init_mongo_db(settings)


async def init_db() -> object:
    """Initialize both SQL and MongoDB databases."""
    _, mongo_db = await asyncio.gather(init_sql_db(), init_mongo_db())
    return mongo_db
