from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "7c9e4b2a1d80"
down_revision: Union[str, Sequence[str], None] = "3bf23cb33549"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("metric_snapshots") as batch_op:
        batch_op.add_column(sa.Column("swap_total_mb", sa.Float(), nullable=True, server_default="0"))
        batch_op.add_column(sa.Column("swap_used_mb", sa.Float(), nullable=True, server_default="0"))
        batch_op.add_column(sa.Column("swap_percent", sa.Float(), nullable=True, server_default="0"))

    with op.batch_alter_table("alerts") as batch_op:
        batch_op.alter_column(
            "telegram_sent",
            existing_type=sa.String(length=8),
            type_=sa.String(length=16),
            existing_nullable=True,
        )
        batch_op.add_column(
            sa.Column("is_resolved", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_index("ix_alerts_resolved", ["is_resolved"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("alerts") as batch_op:
        batch_op.drop_index("ix_alerts_resolved")
        batch_op.drop_column("resolved_at")
        batch_op.drop_column("is_resolved")
        batch_op.alter_column(
            "telegram_sent",
            existing_type=sa.String(length=16),
            type_=sa.String(length=8),
            existing_nullable=True,
        )

    with op.batch_alter_table("metric_snapshots") as batch_op:
        batch_op.drop_column("swap_percent")
        batch_op.drop_column("swap_used_mb")
        batch_op.drop_column("swap_total_mb")
