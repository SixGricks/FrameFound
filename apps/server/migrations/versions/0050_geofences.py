"""Courses: named outlines on the map

`geofences` holds an outline and a name (media/geofences.py). Everything
located inside one is listed as one place under that name. Nothing on an
asset changes: the outline is consulted when places are listed.

Additive only: one new table.

Revision ID: 0050
Revises: 0049
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0050"
down_revision: str | None = "0049"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "geofences",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False, unique=True),
        sa.Column("ring", sa.JSON(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table("geofences")
