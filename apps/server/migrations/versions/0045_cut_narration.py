"""A cut can carry a reading the Speaker made

`cuts.narration_id` names the `spoken_audio` row whose file lies under the
cut on a track of its own, so the cut downloads again with it and history
can say it carries a synthetic voice (ADR-0029).

Additive only: one nullable column, nothing existing is rewritten.

Revision ID: 0045
Revises: 0044
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0045"
down_revision: str | None = "0044"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("cuts", sa.Column("narration_id", sa.Uuid(), nullable=True))


def downgrade() -> None:
    op.drop_column("cuts", "narration_id")
