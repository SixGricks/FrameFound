"""A second set of search vectors, filled beside the first

`search_indexes` is one row for each installed search model whose vectors
are being made beside the ones search reads now; `frame_vectors` holds one
frame's vector in one of them (ADR-0028). The vector column has no fixed
length: a model's vectors are as long as that model makes them. Search
does not read these tables yet, and no index for nearest-neighbour search
is built here: that comes with the query that uses it.

Additive only: two new tables, nothing existing is rewritten.

Revision ID: 0044
Revises: 0043
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "search_indexes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "model_id",
            sa.Uuid(),
            sa.ForeignKey("local_models.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("repo_id", sa.String(200), nullable=False),
        sa.Column("revision", sa.String(64), nullable=False),
        sa.Column("dimensions", sa.Integer(), nullable=True),
        sa.Column("state", sa.String(12), nullable=False, server_default="filling"),
        sa.Column("estimate_seconds", sa.Float(), nullable=True),
        sa.Column("estimate_bytes", sa.BigInteger(), nullable=True),
        sa.Column("seconds_spent", sa.Float(), nullable=False, server_default="0"),
        sa.Column(
            "requested_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("complete_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("repo_id", "revision"),
    )
    postgres = op.get_bind().dialect.name == "postgresql"
    op.create_table(
        "frame_vectors",
        sa.Column(
            "search_index_id",
            sa.Uuid(),
            sa.ForeignKey("search_indexes.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "frame_id",
            sa.Uuid(),
            sa.ForeignKey("frames.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        # SQLite (tests): JSON round-trip, as for `frames.embedding`.
        *([] if postgres else [sa.Column("vector", sa.JSON(), nullable=True)]),
    )
    if postgres:
        op.execute("ALTER TABLE frame_vectors ADD COLUMN vector vector")
    op.create_index("ix_frame_vectors_frame_id", "frame_vectors", ["frame_id"])


def downgrade() -> None:
    op.drop_index("ix_frame_vectors_frame_id", table_name="frame_vectors")
    op.drop_table("frame_vectors")
    op.drop_table("search_indexes")
