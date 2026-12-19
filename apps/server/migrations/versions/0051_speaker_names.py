"""A name on a line of a transcript

`transcript_segments.speaker_person_id` is the person the operator said
was talking, and `speaker_state` says which answer the line has:
``confirmed`` or ``refused`` (the person on screen is not the one talking;
do not offer again). Null: not answered (media/who_spoke.py).

No foreign key on the person, as with a face's `recheck_person_id`: SQLite
cannot add one to a table that exists, and the code that merges or forgets
a person moves or clears these itself.

Additive only: two nullable columns and an index.

Revision ID: 0051
Revises: 0050
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0051"
down_revision: str | None = "0050"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("transcript_segments", sa.Column("speaker_person_id", sa.Uuid(), nullable=True))
    op.add_column(
        "transcript_segments", sa.Column("speaker_state", sa.String(length=16), nullable=True)
    )
    op.create_index(
        "ix_transcript_segments_speaker_person_id",
        "transcript_segments",
        ["speaker_person_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_transcript_segments_speaker_person_id", table_name="transcript_segments")
    op.drop_column("transcript_segments", "speaker_state")
    op.drop_column("transcript_segments", "speaker_person_id")
