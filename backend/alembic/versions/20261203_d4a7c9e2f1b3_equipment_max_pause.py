"""equipment_configs: max_pause_sec (pauza bardoshi) va signal_version (tayanch farqi shkalasi)

signal_version: 1 — eski xom yorqinlik farqi; 2 — yorug'likka chidamli (ZNCC asosli) farq. Mavjud
qatorlar 1 bo'lib qoladi: UI "chiqdi/qaytdi" chegaralarini qayta kalibrlashni so'raydi.

Revision ID: d4a7c9e2f1b3
Revises: b7e4d1a9c2f0
Create Date: 2026-12-03 12:00:00

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d4a7c9e2f1b3"
down_revision: Union[str, Sequence[str], None] = "b7e4d1a9c2f0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("equipment_configs", sa.Column("max_pause_sec", sa.Float(), nullable=True))
    op.add_column(
        "equipment_configs", sa.Column("signal_version", sa.Integer(), nullable=False, server_default=sa.text("1"))
    )
    op.alter_column("equipment_configs", "signal_version", server_default=sa.text("2"))


def downgrade() -> None:
    op.drop_column("equipment_configs", "signal_version")
    op.drop_column("equipment_configs", "max_pause_sec")
