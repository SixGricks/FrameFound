"""A tag list for each library

`library_tags` says which tags apply to a library (media/tag_vocabulary.py).
A library with no rows uses every tag, so nothing changes until a list is
chosen.

Additive only: one new table.

Revision ID: 0049
Revises: 0048
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0049"
down_revision: str | None = "0048"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "library_tags",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "library_id",
            sa.Uuid(),
            sa.ForeignKey("libraries.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "tag_id", sa.Uuid(), sa.ForeignKey("tags.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("library_id", "tag_id", name="uq_library_tag"),
    )
    op.create_index("ix_library_tags_library_id", "library_tags", ["library_id"])
    op.create_index("ix_library_tags_tag_id", "library_tags", ["tag_id"])


def downgrade() -> None:
    op.drop_index("ix_library_tags_tag_id", table_name="library_tags")
    op.drop_index("ix_library_tags_library_id", table_name="library_tags")
    op.drop_table("library_tags")
