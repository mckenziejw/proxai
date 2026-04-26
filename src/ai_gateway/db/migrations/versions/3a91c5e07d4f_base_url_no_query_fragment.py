"""tighten base_url shape: reject query strings and fragments

The previous CHECK only required `^https?://...$` and `/readyz`'s urlparse
guard checked scheme + netloc.  A value like
`https://api.openai.com/v1?x=1` passed both, then composed into
`https://api.openai.com/v1?x=1/chat/completions` at request time — the
query string consumes the path tail.

The tightened CHECK forbids `?` and `#` anywhere in the URL.  Existing
data already conforms (the test fixtures use clean prefixes); if a
production row happens to contain a query string, the migration will
fail with the constraint name and the operator can fix it.

Revision ID: 3a91c5e07d4f
Revises: f29a4e8b1c63
Create Date: 2026-04-26 18:30:00.000000

"""
from alembic import op


revision = '3a91c5e07d4f'
down_revision = 'f29a4e8b1c63'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Drop the previous (looser) shape constraint and replace with one
    # that also forbids `?` and `#`.
    op.drop_constraint(
        "ck_model_deployments_base_url_shape", "model_deployments", type_="check",
    )
    op.create_check_constraint(
        "ck_model_deployments_base_url_shape",
        "model_deployments",
        r"base_url ~ '^https?://[^?#[:space:]]+$'",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_model_deployments_base_url_shape", "model_deployments", type_="check",
    )
    op.create_check_constraint(
        "ck_model_deployments_base_url_shape",
        "model_deployments",
        "base_url ~ '^https?://[^[:space:]]+$'",
    )
