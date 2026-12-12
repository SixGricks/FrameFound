"""Glossary, word timing and corrections for transcripts

`libraries.glossary` holds the names a library's people say, with the wrong
spellings they have been heard as. Speech recognition is given the terms as
hints, and the known mis-hearings are put right in what it writes.

`transcript_segments.words` keeps each word's start and end, so a select or
a cut can be trimmed to the gap between words. `transcript_segments.heard`
keeps what the recogniser wrote the first time a segment's text is changed,
by the glossary or by hand, so a correction never loses the original.

`transcripts.corrected_at` records a correction made by hand; a transcript
that has one is not replaced when the file is listened to again.

Additive only: one defaulted column and three nullable ones. No row is
rewritten here; existing transcripts change only when an operator runs
`framefound ops glossary --apply`.

Revision ID: 0038
Revises: 0037
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("libraries") as batch:
        batch.add_column(sa.Column("glossary", sa.JSON(), nullable=False, server_default="[]"))

    with op.batch_alter_table("transcripts") as batch:
        batch.add_column(sa.Column("corrected_at", sa.DateTime(timezone=True), nullable=True))

    with op.batch_alter_table("transcript_segments") as batch:
        batch.add_column(sa.Column("words", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("heard", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("transcript_segments") as batch:
        batch.drop_column("heard")
        batch.drop_column("words")

    with op.batch_alter_table("transcripts") as batch:
        batch.drop_column("corrected_at")

    with op.batch_alter_table("libraries") as batch:
        batch.drop_column("glossary")
