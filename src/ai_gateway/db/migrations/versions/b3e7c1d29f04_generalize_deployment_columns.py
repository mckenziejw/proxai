"""generalize deployment columns

Renames ``model_deployments`` columns to drop the ``azure_`` prefix, makes
``api_version`` nullable (direct providers do not use it), and adds an
``endpoint_style`` column.  Also renames ``usage_events.azure_deployment``
to ``upstream_url`` to match the value it has always carried.

Revision ID: b3e7c1d29f04
Revises: 6da7d69a8b01
Create Date: 2026-04-26 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'b3e7c1d29f04'
down_revision = '6da7d69a8b01'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column('model_deployments', 'azure_base_url', new_column_name='base_url')
    op.alter_column(
        'model_deployments', 'azure_api_version',
        new_column_name='api_version', existing_type=sa.String(length=50),
        nullable=True,
    )
    op.alter_column('model_deployments', 'azure_key_ref', new_column_name='key_ref')
    op.add_column(
        'model_deployments',
        sa.Column('endpoint_style', sa.String(length=32), nullable=False,
                  server_default='azure_foundry'),
    )
    op.alter_column('model_deployments', 'endpoint_style', server_default=None)

    op.alter_column('usage_events', 'azure_deployment', new_column_name='upstream_url')


def downgrade() -> None:
    op.alter_column('usage_events', 'upstream_url', new_column_name='azure_deployment')

    op.drop_column('model_deployments', 'endpoint_style')
    op.alter_column('model_deployments', 'key_ref', new_column_name='azure_key_ref')
    # The previous schema had `azure_api_version NOT NULL`; direct-provider
    # rows added since the upgrade may have NULL there.  Backfill with an
    # empty string before flipping the column back to NOT NULL so the
    # downgrade doesn't fail with a constraint violation.
    op.execute("UPDATE model_deployments SET api_version = '' WHERE api_version IS NULL")
    op.alter_column(
        'model_deployments', 'api_version',
        new_column_name='azure_api_version', existing_type=sa.String(length=50),
        nullable=False,
    )
    op.alter_column('model_deployments', 'base_url', new_column_name='azure_base_url')
