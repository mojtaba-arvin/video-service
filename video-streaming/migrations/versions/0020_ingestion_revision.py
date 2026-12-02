"""Persist monotonic revisions for durable incremental ingestion.

Revision ID: 0020_ingestion_revision
Revises: 0019_capacity_reservations
"""

from alembic import op
import sqlalchemy as sa


revision = "0020_ingestion_revision"
down_revision = "0019_capacity_reservations"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workflow_ingestions",
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_workflow_ingestion_revision",
        "workflow_ingestions",
        "revision >= 0",
    )
    op.alter_column(
        "workflow_ingestions",
        "revision",
        server_default=None,
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(
        sa.text("LOCK TABLE workflow_ingestions IN ACCESS EXCLUSIVE MODE")
    )
    op.drop_constraint(
        "ck_workflow_ingestion_revision",
        "workflow_ingestions",
        type_="check",
    )
    op.drop_column("workflow_ingestions", "revision")
