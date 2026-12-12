"""December fixes: capture-time rules, hot folders, counted frames, damaged files

`libraries` learns four settings: `time_zone` (the zone its cameras' clocks
are set to, so a capture time a file gives without an offset can be read as
wall clock there instead of as UTC), `capture_time_rules` (folder and camera
exceptions to it), `hot_folders` (where new footage lands, listed every few
minutes because a network share reports nothing another computer copies onto
it) and `output_folder` (where built timelines are written).

`assets` keeps what the fixes need to stay fixed: `frame_count` (the frames
the container says it holds, counted rather than worked out from the
duration), `damaged` (why a file cannot be used, found at ingest), and
`captured_wall` with `captured_rule` (the capture time as the file gives it
and the rule that placed it in UTC, so a changed zone is re-applied without
reading the file again).

`scans.folder` scopes a scan to one folder.

Additive only: nullable or defaulted columns on three tables. No row is
rewritten here; existing capture times change only when an operator runs
`framefound ops fix_capture_times --apply`.

Revision ID: 0037
Revises: 0036
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("libraries") as batch:
        batch.add_column(sa.Column("time_zone", sa.String(64), nullable=True))
        batch.add_column(
            sa.Column("capture_time_rules", sa.JSON(), nullable=False, server_default="{}")
        )
        batch.add_column(
            sa.Column("hot_folders", sa.JSON(), nullable=False, server_default='["To Sort"]')
        )
        batch.add_column(sa.Column("output_folder", sa.String(1024), nullable=True))

    with op.batch_alter_table("assets") as batch:
        batch.add_column(sa.Column("frame_count", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("damaged", sa.String(200), nullable=True))
        batch.add_column(sa.Column("captured_wall", sa.DateTime(timezone=False), nullable=True))
        batch.add_column(sa.Column("captured_rule", sa.String(80), nullable=True))

    with op.batch_alter_table("scans") as batch:
        batch.add_column(sa.Column("folder", sa.String(2048), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("scans") as batch:
        batch.drop_column("folder")

    with op.batch_alter_table("assets") as batch:
        for name in ("captured_rule", "captured_wall", "damaged", "frame_count"):
            batch.drop_column(name)

    with op.batch_alter_table("libraries") as batch:
        for name in ("output_folder", "hot_folders", "capture_time_rules", "time_zone"):
            batch.drop_column(name)
