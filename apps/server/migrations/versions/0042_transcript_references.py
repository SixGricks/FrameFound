"""A hand-corrected transcript's words are kept when it is made again

`transcript_references` holds, for one clip, the lines somebody corrected
by hand, written the moment that transcript is replaced by listening again
(a redo of one clip, or a library's redo told to include corrected ones).
"Compare on your corrected clips" reads them, so a clip stays a reference
after its transcript has been redone by a better model.

Additive only: a new table, nothing existing is rewritten.

Revision ID: 0042
Revises: 0041
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "transcript_references",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "asset_id",
            sa.Uuid(),
            sa.ForeignKey("assets.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("corrected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("written_by", sa.String(100), nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column(
            "kept_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )


def downgrade() -> None:
    op.drop_table("transcript_references")
