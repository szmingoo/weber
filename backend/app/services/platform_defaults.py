from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.auth import hash_password
from app.database import SessionLocal
from app.models import PlatformRoleModuleVisibility, PlatformUser
from app.services.platform_modules import DEFAULT_MODULES

async def ensure_platform_defaults() -> None:
    """Create the bootstrap administrator and default role visibility rows."""
    async with SessionLocal() as db:
        await db.execute(
            insert(PlatformUser)
            .values(
                phone="00000000000",
                username="admin",
                password_hash=hash_password("admin123"),
                role="admin",
                created_at=datetime.now(),
            )
            .on_conflict_do_nothing(index_elements=["username"])
        )
        admin = await db.scalar(
            select(PlatformUser).where(func.lower(PlatformUser.username) == "admin")
        )
        if admin is not None and admin.role != "admin":
            admin.role = "admin"

        await db.execute(
            insert(PlatformRoleModuleVisibility)
            .values(role="user", modules=DEFAULT_MODULES)
            .on_conflict_do_nothing(index_elements=["role"])
        )
        await db.commit()
