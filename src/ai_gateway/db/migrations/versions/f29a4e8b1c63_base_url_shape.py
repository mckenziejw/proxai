"""require model_deployments.base_url to be an http(s) URL

A row with `base_url=''` or `base_url='not a url'` passes every prior
constraint and request_builder.validate_deployment() (which only
checked key_ref + provider/style + api_version), so /readyz reports
the deployment as healthy.  Then every actual request 500s when the
upstream client tries to use the composed URL.

This CHECK encodes the minimum shape: starts with http:// or https://
followed by at least one non-whitespace character.  It's deliberately
permissive — full URL validation lives in
`request_builder.validate_deployment()` via urlparse.

Revision ID: f29a4e8b1c63
Revises: e8b2d34c57f9
Create Date: 2026-04-26 17:30:00.000000

"""
from alembic import op


revision = 'f29a4e8b1c63'
down_revision = 'e8b2d34c57f9'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_check_constraint(
        "ck_model_deployments_base_url_shape",
        "model_deployments",
        "base_url ~ '^https?://[^[:space:]]+$'",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_model_deployments_base_url_shape",
        "model_deployments",
        type_="check",
    )
