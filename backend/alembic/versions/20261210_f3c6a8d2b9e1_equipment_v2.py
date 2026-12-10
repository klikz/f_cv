"""equipment_configs.v2 (3-usul "V2" — cv_grok runtime mantig'i) va equipment_teach_sessions

method endi `v2` qiymatini ham oladi (String(8) ga sig'adi). V2 sozlamalari bitta JSONB ustunda.

Revision ID: f3c6a8d2b9e1
Revises: e8b2f5a1c7d4
Create Date: 2026-12-10 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f3c6a8d2b9e1"
down_revision: str | Sequence[str] | None = "e8b2f5a1c7d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("equipment_configs", sa.Column("v2", postgresql.JSONB(), nullable=True))
    op.create_table(
        "equipment_teach_sessions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("camera_id", sa.Integer(), sa.ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("roi_hash", sa.String(16), nullable=False),
        sa.Column("marks", postgresql.JSONB(), nullable=False),
        sa.Column("excluded", postgresql.JSONB(), nullable=False),
        sa.Column("samples", postgresql.JSONB(), nullable=True),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("error", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_equipment_teach_sessions_camera_id", "equipment_teach_sessions", ["camera_id"])


def downgrade() -> None:
    op.drop_index("ix_equipment_teach_sessions_camera_id", table_name="equipment_teach_sessions")
    op.drop_table("equipment_teach_sessions")
    op.drop_column("equipment_configs", "v2")
