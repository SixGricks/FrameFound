"""An index for the Tags page's counts

The Tags page asks, for every tag, how many pictures are tagged and how
many suggestions wait: two counts over `asset_tags`, grouped by tag, each
narrowed by `source`. The index on `source` alone found the rows and then
read each one for its tag. With `tag_id` beside it the index holds
everything the count needs. On a catalogue of 270,000 links the tagged
count went from about 115 ms to about 40 ms on SQLite, and the waiting
count from 15 ms to 2 ms.

Additive only: one index.

Revision ID: 0053
Revises: 0052
"""

from alembic import op

revision: str = "0053"
down_revision: str | None = "0052"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_index("ix_asset_tags_source_tag", "asset_tags", ["source", "tag_id"])


def downgrade() -> None:
    op.drop_index("ix_asset_tags_source_tag", table_name="asset_tags")
