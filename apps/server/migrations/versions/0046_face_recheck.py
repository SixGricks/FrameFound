"""Re-check faces: the passes, and which pass made a guess

`face_recheck_runs` is one row for each pass that carries what was learned
about people back to the faces already in the catalogue: its report, its
progress, and the People page's figures before and after it
(ai/face_recheck.py). `faces.recheck_run_id` and `faces.recheck_person_id`
say which pass made a face a guess or a suggestion and for whom, so the
next report can count how many the operator accepted and refused.

A face set aside for being under 40 pixels is `source='small'`: a value,
not a column.

Additive only: one new table and two nullable columns, nothing existing is
rewritten.

Revision ID: 0046
Revises: 0045
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0046"
down_revision: str | None = "0045"
branch_labels: str | None = None
depends_on: str | None = None

FK_NAME = "fk_faces_recheck_run_id"


def upgrade() -> None:
    op.create_table(
        "face_recheck_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("trigger", sa.String(12), nullable=False, server_default="button"),
        sa.Column("state", sa.String(12), nullable=False, server_default="queued"),
        sa.Column("apply_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("applied", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("not_before", sa.DateTime(timezone=True), nullable=True),
        sa.Column("phase", sa.String(40), nullable=False, server_default=""),
        sa.Column("done", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("message", sa.String(500), nullable=False, server_default=""),
        sa.Column("report", sa.JSON(), nullable=True),
        sa.Column("before", sa.JSON(), nullable=True),
        sa.Column("after", sa.JSON(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_face_recheck_runs_state", "face_recheck_runs", ["state"])

    op.add_column("faces", sa.Column("recheck_run_id", sa.Uuid(), nullable=True))
    op.add_column("faces", sa.Column("recheck_person_id", sa.Uuid(), nullable=True))
    op.create_index("ix_faces_recheck_run_id", "faces", ["recheck_run_id"])
    # As in 0015: SQLite has no ALTER for constraints, and production is
    # PostgreSQL, where the rule has to hold. SET NULL: deleting a pass's
    # row must not delete a face.
    if op.get_bind().dialect.name == "postgresql":
        op.create_foreign_key(
            FK_NAME, "faces", "face_recheck_runs", ["recheck_run_id"], ["id"], ondelete="SET NULL"
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.drop_constraint(FK_NAME, "faces", type_="foreignkey")
    op.drop_index("ix_faces_recheck_run_id", table_name="faces")
    op.drop_column("faces", "recheck_person_id")
    op.drop_column("faces", "recheck_run_id")
    op.drop_index("ix_face_recheck_runs_state", table_name="face_recheck_runs")
    op.drop_table("face_recheck_runs")
