"""azure_foundry deployments must have api_version set

A `model_deployments` row with `endpoint_style='azure_foundry'` is
unusable without `api_version` — the URL builder produces
``?api-version=None`` (literal "None") which Foundry rejects.  This
constraint encodes the rule at the DB level.

Note: if the migration fails with "check constraint violated", the
existing rows are already broken — fix them (`UPDATE
model_deployments SET api_version = '...' WHERE ...`) and re-run.

Revision ID: d5a1f7c20a18
Revises: c4f8a92e1d05
Create Date: 2026-04-26 14:30:00.000000

"""
from alembic import op


revision = 'd5a1f7c20a18'
down_revision = 'c4f8a92e1d05'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_check_constraint(
        "ck_model_deployments_azure_requires_api_version",
        "model_deployments",
        "endpoint_style != 'azure_foundry' OR api_version IS NOT NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_model_deployments_azure_requires_api_version",
        "model_deployments",
        type_="check",
    )
