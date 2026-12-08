"""Forward-create the tenant expired-lease index for existing installations.

Revision ID: 0021_tenant_expired_lease_index
Revises: 0020_ingestion_revision
"""

from alembic import op


revision = "0021_tenant_expired_lease_index"
down_revision = "0020_ingestion_revision"
branch_labels = None
depends_on = None


def upgrade():
    # 0019 created this index for fresh installs, but installations that had
    # already applied the original 0019 revision do not rerun that migration.
    # IF NOT EXISTS safely covers both histories during a rolling upgrade.
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_workflow_outbox_tenant_expired_lease "
        "ON workflow_outbox "
        "(tenant_id, lease_expires_at, available_at, created_at, id) "
        "WHERE state = 'PROCESSING' AND lease_expires_at IS NOT NULL"
    )
    # max_attempts is a caller-supplied threshold (1..100). Leading with
    # attempts lets PostgreSQL seek past below-budget expired lease rows.
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_workflow_outbox_exhausted_lease "
        "ON workflow_outbox "
        "(attempts DESC, lease_expires_at, created_at, id, tenant_id) "
        "WHERE state = 'PROCESSING' AND lease_expires_at IS NOT NULL"
    )


def downgrade():
    op.execute(
        "DROP INDEX IF EXISTS ix_workflow_outbox_exhausted_lease"
    )
    op.execute(
        "DROP INDEX IF EXISTS ix_workflow_outbox_tenant_expired_lease"
    )
