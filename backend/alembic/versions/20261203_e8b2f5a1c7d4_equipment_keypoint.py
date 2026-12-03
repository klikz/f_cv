"""equipment_configs: ish vaqtini aniqlash usuli (method) va "Nuqta kuzatuvi" sozlamalari

method: zone — "Zona harakati" (mavjud mantiq, barcha eski qatorlar), keypoint — "Nuqta kuzatuvi".

Revision ID: e8b2f5a1c7d4
Revises: d4a7c9e2f1b3
Create Date: 2026-12-03 15:00:00

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e8b2f5a1c7d4"
down_revision: Union[str, Sequence[str], None] = "d4a7c9e2f1b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "equipment_configs", sa.Column("method", sa.String(8), nullable=False, server_default=sa.text("'zone'"))
    )
    op.add_column("equipment_configs", sa.Column("kp_point", postgresql.JSONB(), nullable=True))
    op.add_column(
        "equipment_configs", sa.Column("kp_patch", sa.Float(), nullable=False, server_default=sa.text("0.05"))
    )
    op.add_column("equipment_configs", sa.Column("kp_waypoints", postgresql.JSONB(), nullable=True))
    op.add_column(
        "equipment_configs", sa.Column("kp_tolerance_pct", sa.Float(), nullable=False, server_default=sa.text("15"))
    )


def downgrade() -> None:
    for c in ("kp_tolerance_pct", "kp_waypoints", "kp_patch", "kp_point", "method"):
        op.drop_column("equipment_configs", c)
