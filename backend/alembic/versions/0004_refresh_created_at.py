"""refresh_tokens.created_at: время создания refresh-сессии (DATABASE §3.1, D-6)

Revision ID: 0004_refresh_created_at
Revises: 0003_domain
Create Date: 2026-12-30

created_at NOT NULL DEFAULT now(): существующие сессии получают время миграции.
Права ролей не меняются (ALTER TABLE — DDL под cp_migrations).
"""

from alembic import op

revision = "0004_refresh_created_at"
down_revision = "0003_domain"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE refresh_tokens ADD COLUMN created_at timestamptz NOT NULL DEFAULT now()"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE refresh_tokens DROP COLUMN created_at")
