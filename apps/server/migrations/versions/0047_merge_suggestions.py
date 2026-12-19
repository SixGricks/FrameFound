"""Merge suggestions, remembered refusals, and merges that can be undone

`person_merge_suggestions` holds the pairs of groups a re-check pass thinks
may be one person; `person_pair_refusals` remembers "not the same" for a
pair so it is not offered again; `person_merges` records each merge (who
was folded in, which faces came with them and what each was) so it can be
undone (ai/merge_suggestions.py).

Additive only: three new tables, nothing existing is rewritten.

Revision ID: 0047
Revises: 0046
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "person_merge_suggestions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "keep_id", sa.Uuid(), sa.ForeignKey("people.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "other_id", sa.Uuid(), sa.ForeignKey("people.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("kind", sa.SmallInteger(), nullable=False, server_default="2"),
        sa.Column("score", sa.Float(), nullable=False, server_default="0"),
        sa.Column("agreeing", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("compared", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("later", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("keep_id", "other_id"),
    )
    op.create_index("ix_person_merge_suggestions_keep_id", "person_merge_suggestions", ["keep_id"])
    op.create_index(
        "ix_person_merge_suggestions_other_id", "person_merge_suggestions", ["other_id"]
    )

    op.create_table(
        "person_pair_refusals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("a_id", sa.Uuid(), nullable=False),
        sa.Column("b_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("a_id", "b_id"),
    )
    op.create_index("ix_person_pair_refusals_a_id", "person_pair_refusals", ["a_id"])
    op.create_index("ix_person_pair_refusals_b_id", "person_pair_refusals", ["b_id"])

    op.create_table(
        "person_merges",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "target_id", sa.Uuid(), sa.ForeignKey("people.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("source_name", sa.String(120), nullable=False, server_default=""),
        sa.Column("source_row", sa.JSON(), nullable=False),
        sa.Column("faces", sa.JSON(), nullable=False),
        sa.Column("suggested", sa.JSON(), nullable=False),
        sa.Column("face_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_person_merges_target_id", "person_merges", ["target_id"])


def downgrade() -> None:
    op.drop_index("ix_person_merges_target_id", table_name="person_merges")
    op.drop_table("person_merges")
    op.drop_index("ix_person_pair_refusals_b_id", table_name="person_pair_refusals")
    op.drop_index("ix_person_pair_refusals_a_id", table_name="person_pair_refusals")
    op.drop_table("person_pair_refusals")
    op.drop_index("ix_person_merge_suggestions_other_id", table_name="person_merge_suggestions")
    op.drop_index("ix_person_merge_suggestions_keep_id", table_name="person_merge_suggestions")
    op.drop_table("person_merge_suggestions")
