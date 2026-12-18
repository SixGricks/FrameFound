"""The music under a cut

`cuts.music_asset_id` is the sound file laid under a cut on two linked
tracks, left and right, and `cuts.music_gain_db` the level it was given
(nle/fcp7.Music). Kept so that downloading the cut again, or revising
it, still has its music.

No foreign key on the asset, as with a line's speaker: SQLite cannot add
one to a table that exists, and a song that has left the catalogue is
left out of the timeline rather than stopping it.

Additive only: two nullable columns.

Revision ID: 0052
Revises: 0051
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0052"
down_revision: str | None = "0051"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("cuts", sa.Column("music_asset_id", sa.Uuid(), nullable=True))
    op.add_column("cuts", sa.Column("music_gain_db", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("cuts", "music_gain_db")
    op.drop_column("cuts", "music_asset_id")
