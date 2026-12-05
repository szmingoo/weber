"""Add platform roles and per-role sidebar module visibility."""

import base64
import hashlib
import secrets
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "052_platform_roles"
down_revision = "051_platform_users"
branch_labels = None
depends_on = None

MODULES = [
    "/dashboard",
    "/tasks",
    "/schedules",
    "/apitest/interfaces",
    "/performancetest",
    "/smart-test",
]


def _admin_password_hash() -> str:
    rounds = 120_000
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", b"admin123", salt, rounds)
    encode = lambda value: base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")
    return f"pbkdf2_sha256${rounds}${encode(salt)}${encode(digest)}"


def upgrade() -> None:
    op.add_column(
        "platform_users",
        sa.Column("role", sa.String(length=16), server_default="user", nullable=False),
    )
    op.create_table(
        "platform_role_module_visibility",
        sa.Column("role", sa.String(length=16), primary_key=True),
        sa.Column(
            "modules",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )

    bind = op.get_bind()
    users = sa.table(
        "platform_users",
        sa.column("phone", sa.String),
        sa.column("username", sa.String),
        sa.column("password_hash", sa.String),
        sa.column("role", sa.String),
        sa.column("created_at", sa.DateTime),
    )
    admin = bind.execute(
        sa.select(users.c.username).where(sa.func.lower(users.c.username) == "admin")
    ).first()
    password_hash = _admin_password_hash()
    if admin is None:
        bind.execute(
            users.insert().values(
                phone="00000000000",
                username="admin",
                password_hash=password_hash,
                role="admin",
                created_at=datetime.now(),
            )
        )
    else:
        bind.execute(
            users.update()
            .where(sa.func.lower(users.c.username) == "admin")
            .values(role="admin", password_hash=password_hash)
        )

    visibility = sa.table(
        "platform_role_module_visibility",
        sa.column("role", sa.String),
        sa.column("modules", postgresql.JSONB),
    )
    for role in ("admin", "user"):
        bind.execute(visibility.insert().values(role=role, modules=MODULES))


def downgrade() -> None:
    op.drop_table("platform_role_module_visibility")
    op.drop_column("platform_users", "role")
