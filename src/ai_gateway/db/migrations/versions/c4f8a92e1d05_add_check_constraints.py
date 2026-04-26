"""add check constraints on enum-like and positive-int columns

Adds DB-level guards that match the value tuples in db/models.py
(`PROVIDERS`, `ENDPOINT_STYLES`, `TOKEN_KINDS`) and rejects rows that
would crash the limiter (`rpm_limit <= 0`) or admit zero-concurrency
tokens (`concurrency_limit <= 0`).

Revision ID: c4f8a92e1d05
Revises: b3e7c1d29f04
Create Date: 2026-04-26 13:00:00.000000

"""
from alembic import op


revision = 'c4f8a92e1d05'
down_revision = 'b3e7c1d29f04'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_check_constraint(
        "ck_model_deployments_provider",
        "model_deployments",
        "provider IN ('openai', 'anthropic')",
    )
    op.create_check_constraint(
        "ck_model_deployments_endpoint_style",
        "model_deployments",
        "endpoint_style IN ('azure_foundry', 'openai_direct', 'anthropic_direct')",
    )
    op.create_check_constraint(
        "ck_tokens_kind",
        "tokens",
        "kind IN ('student', 'dev', 'service')",
    )
    op.create_check_constraint(
        "ck_tokens_rpm_limit_positive",
        "tokens",
        "rpm_limit > 0",
    )
    op.create_check_constraint(
        "ck_tokens_concurrency_limit_positive",
        "tokens",
        "concurrency_limit > 0",
    )


def downgrade() -> None:
    op.drop_constraint("ck_tokens_concurrency_limit_positive", "tokens", type_="check")
    op.drop_constraint("ck_tokens_rpm_limit_positive", "tokens", type_="check")
    op.drop_constraint("ck_tokens_kind", "tokens", type_="check")
    op.drop_constraint("ck_model_deployments_endpoint_style", "model_deployments", type_="check")
    op.drop_constraint("ck_model_deployments_provider", "model_deployments", type_="check")
