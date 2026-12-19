"""How old a face looks

`faces.age` is the age model's reading of a face (ai/faces.py), and
`people.born_estimate` is about when a person was born, worked out from
their confirmed faces' ages and the dates of those pictures. Together
they let a child be told from somebody years older without anyone typing
a birthday (ai/people.py, "ages").

Additive only: two nullable columns.

Revision ID: 0055
Revises: 0054
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0055"
down_revision: str | None = "0054"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("faces", sa.Column("age", sa.Float(), nullable=True))
    op.add_column("people", sa.Column("born_estimate", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("people", "born_estimate")
    op.drop_column("faces", "age")
