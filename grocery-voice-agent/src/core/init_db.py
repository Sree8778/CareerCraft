"""Create tables (dev convenience; use Alembic migrations in production).

    python -m src.core.init_db
"""

import asyncio

from src.core.config import get_settings
from src.core.database import create_engine
from src.models.db import Base


async def main() -> None:
    engine = create_engine(get_settings())
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
