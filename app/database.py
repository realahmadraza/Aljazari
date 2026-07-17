import logging
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from app.config import settings

logger = logging.getLogger(__name__)

engine = create_async_engine(
    settings.database_url,
    pool_size=settings.database_pool_size,
    max_overflow=settings.database_max_overflow,
    echo=settings.debug,
    pool_pre_ping=True,
)

AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


# Additive migrations for databases created by v1 (create_all does not alter
# existing tables/types). Every statement is idempotent.
_ENUM_MIGRATIONS = [
    "ALTER TYPE projectstatus ADD VALUE IF NOT EXISTS 'chunked'",
    "ALTER TYPE projectstatus ADD VALUE IF NOT EXISTS 'generating_media'",
    "ALTER TYPE projectstatus ADD VALUE IF NOT EXISTS 'assembling'",
]
_COLUMN_MIGRATIONS = [
    "ALTER TABLE video_projects ADD COLUMN IF NOT EXISTS voice VARCHAR(100) NOT NULL DEFAULT 'en-US-AriaNeural'",
    "ALTER TABLE video_projects ADD COLUMN IF NOT EXISTS final_video_path TEXT",
    "ALTER TABLE video_projects ADD COLUMN IF NOT EXISTS final_duration_ms INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE video_projects ADD COLUMN IF NOT EXISTS failed_stage VARCHAR(30)",
]


async def init_db():
    import app.models.video  # noqa: F401 — registers models with Base.metadata

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # ALTER TYPE ... ADD VALUE must run outside a transaction block.
    auto_engine = engine.execution_options(isolation_level="AUTOCOMMIT")
    async with auto_engine.connect() as conn:
        for stmt in _ENUM_MIGRATIONS + _COLUMN_MIGRATIONS:
            try:
                await conn.execute(text(stmt))
            except Exception as e:  # pragma: no cover — best-effort idempotent migration
                logger.warning(f"Migration statement skipped ({stmt[:60]}...): {e}")


async def close_db():
    await engine.dispose()
