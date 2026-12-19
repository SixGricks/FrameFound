"""One face a picture, and birthdays

`people.born_on` is the day a person was born, when the operator has given
it: a picture taken before it cannot be them. `people.eras` is their
confirmed faces by the age they were in the picture, so a child is compared
to how they looked that year (ai/people.py, `eras_for`).

`faces.twin_ok` marks a second face of one person in one frame that the
operator said is them all the same (a mirror). Without it a re-check takes
the weaker of two back (ai/face_recheck.py).

Additive only: two nullable columns and one with a default.

Revision ID: 0054
Revises: 0053
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0054"
down_revision: str | None = "0053"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("people", sa.Column("born_on", sa.Date(), nullable=True))
    op.add_column("people", sa.Column("eras", sa.JSON(), nullable=True))
    op.add_column(
        "faces",
        sa.Column("twin_ok", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("faces", "twin_ok")
    op.drop_column("people", "eras")
    op.drop_column("people", "born_on")
