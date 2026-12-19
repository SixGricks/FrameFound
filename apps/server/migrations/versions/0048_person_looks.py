"""More than one look per person

`people.looks` holds a person's confirmed faces grouped by look: a short
list of references, each with its own match bar (ai/people.py, `looks_for`).
Null for a person with one look, or one not learned since this was added.
It is derived from their confirmed faces and is made again each time they
are learned, so dropping it loses nothing.

Additive only: one nullable column.

Revision ID: 0048
Revises: 0047
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0048"
down_revision: str | None = "0047"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("people", sa.Column("looks", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("people", "looks")
