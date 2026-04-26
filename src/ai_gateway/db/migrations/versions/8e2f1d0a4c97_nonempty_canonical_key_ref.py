"""require model_deployments.canonical and key_ref to be non-empty

`nullable=False` rejects NULL but accepts the empty string.  An active
deployment with `canonical=''` or `key_ref=''` is unusable — the row
matches no client request (`resolve_model` looks up by canonical) or
references no upstream key (`validate_deployment` would raise) — but
its mere presence flips /readyz to 503 with `missing_upstream_keys`,
taking the whole gateway out of rotation for an admin slip.

Revision ID: 8e2f1d0a4c97
Revises: 3a91c5e07d4f
Create Date: 2026-04-26 19:30:00.000000

"""
from alembic import op


revision = '8e2f1d0a4c97'
down_revision = '3a91c5e07d4f'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_check_constraint(
        "ck_model_deployments_canonical_nonempty",
        "model_deployments",
        "canonical <> ''",
    )
    op.create_check_constraint(
        "ck_model_deployments_key_ref_nonempty",
        "model_deployments",
        "key_ref <> ''",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_model_deployments_key_ref_nonempty",
        "model_deployments", type_="check",
    )
    op.drop_constraint(
        "ck_model_deployments_canonical_nonempty",
        "model_deployments", type_="check",
    )
