"""A shot that shows the same picture takes the answer already given

`looks.still_hash` keeps the fingerprint of a shot's middle picture as the
Looker was shown it, and `looks.same_as` names the look whose answer a shot
took because its picture was all but the same (the model was not asked
again). `look_requests.same_picture` counts those for a review.

Additive only. No look is rewritten here: looks from before have no
fingerprint, so nothing takes their answers until they are looked at again.

Revision ID: 0041
Revises: 0040
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("looks") as batch:
        batch.add_column(sa.Column("still_hash", sa.String(16), nullable=True))
        batch.add_column(sa.Column("same_as", sa.Uuid(), nullable=True))
    with op.batch_alter_table("look_requests") as batch:
        batch.add_column(
            sa.Column("same_picture", sa.Integer(), nullable=False, server_default="0")
        )


def downgrade() -> None:
    with op.batch_alter_table("look_requests") as batch:
        batch.drop_column("same_picture")
    with op.batch_alter_table("looks") as batch:
        batch.drop_column("same_as")
        batch.drop_column("still_hash")
