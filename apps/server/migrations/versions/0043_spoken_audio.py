"""Every file the Speaker makes has a row saying it is a synthetic voice

`spoken_audio` holds one row for each generated voice file: the program,
model, build and voice that made it, the script it was given, where the
file is and who asked. It is the catalogue's half of the synthetic mark
(ADR-0029); the file carries the other half in its own metadata.

Additive only: a new table, nothing existing is rewritten.

Revision ID: 0043
Revises: 0042
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "spoken_audio",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("purpose", sa.String(12), nullable=False, server_default="narration"),
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column(
            "library_id",
            sa.Uuid(),
            sa.ForeignKey("libraries.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("path", sa.String(2048), nullable=False),
        sa.Column("fallback", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("engine", sa.String(60), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("model_revision", sa.String(64), nullable=False, server_default=""),
        sa.Column("variant", sa.String(100), nullable=False, server_default=""),
        sa.Column("voice", sa.String(100), nullable=False),
        sa.Column("voice_licence", sa.String(200), nullable=False, server_default=""),
        sa.Column("script", sa.Text(), nullable=False),
        sa.Column("speed", sa.Float(), nullable=False, server_default="1"),
        sa.Column("audio_seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("seconds", sa.Float(), nullable=True),
        sa.Column(
            "requested_by",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_spoken_audio_library_id", "spoken_audio", ["library_id"])
    op.create_index("ix_spoken_audio_created_at", "spoken_audio", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_spoken_audio_created_at", table_name="spoken_audio")
    op.drop_index("ix_spoken_audio_library_id", table_name="spoken_audio")
    op.drop_table("spoken_audio")
