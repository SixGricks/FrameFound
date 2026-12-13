"""Cut points for each transcript segment

`transcript_segments.cut_in_ms` and `cut_out_ms` keep where to cut into and
out of a line of speech: a few frames before its first sound and a little
after its last, in the gaps between words, worked out from the word times
and the level of the proxy's sound when a file is transcribed, or the first
time a timeline uses it.

Additive only: two nullable columns. No transcript is rewritten here.

Revision ID: 0040
Revises: 0039
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("transcript_segments") as batch:
        batch.add_column(sa.Column("cut_in_ms", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("cut_out_ms", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("transcript_segments") as batch:
        batch.drop_column("cut_out_ms")
        batch.drop_column("cut_in_ms")
