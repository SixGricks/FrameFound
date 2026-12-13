"""Loudness of each transcript segment, and a library's dialogue level

`transcript_segments.loudness_lufs` keeps how loud each stretch of speech is
(BS.1770 integrated loudness), measured from the proxy's sound when a file is
transcribed, or the first time a timeline uses it.

`libraries.dialogue_lufs` is the loudness a dialogue piece is brought to in
the timelines built for that library, by a level on the clip. It starts at
-22 LUFS; NULL leaves every piece as it was recorded.

`cut_pieces.gain_db` keeps the level each piece of a recorded cut was given,
so the cut comes back from history with the mix it was built with. NULL on
every piece recorded before this: those cuts stay unlevelled.

Additive only: two nullable columns and one defaulted one. No row is
rewritten here.

Revision ID: 0039
Revises: 0038
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("libraries") as batch:
        batch.add_column(
            sa.Column("dialogue_lufs", sa.Float(), nullable=True, server_default="-22.0")
        )

    with op.batch_alter_table("transcript_segments") as batch:
        batch.add_column(sa.Column("loudness_lufs", sa.Float(), nullable=True))

    with op.batch_alter_table("cut_pieces") as batch:
        batch.add_column(sa.Column("gain_db", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("cut_pieces") as batch:
        batch.drop_column("gain_db")

    with op.batch_alter_table("transcript_segments") as batch:
        batch.drop_column("loudness_lufs")

    with op.batch_alter_table("libraries") as batch:
        batch.drop_column("dialogue_lufs")
