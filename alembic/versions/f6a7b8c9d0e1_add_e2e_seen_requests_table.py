"""add_e2e_seen_requests_table

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-12-10 16:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f6a7b8c9d0e1"
down_revision: Union[str, Sequence[str], None] = "e5f6a7b8c9d0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "e2e_seen_requests",
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("request_id"),
    )
    op.create_index(
        "ix_e2e_seen_requests_received_at", "e2e_seen_requests", ["received_at"]
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_e2e_seen_requests_received_at", table_name="e2e_seen_requests")
    op.drop_table("e2e_seen_requests")
