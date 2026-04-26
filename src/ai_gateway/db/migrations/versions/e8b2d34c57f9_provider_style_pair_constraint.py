"""provider/endpoint_style must form a compatible pair

The earlier per-column CHECKs validate `provider IN (openai, anthropic)`
and `endpoint_style IN (azure_foundry, openai_direct, anthropic_direct)`
independently, but admitted incompatible pairs like
`provider=openai, endpoint_style=anthropic_direct`.  request_builder
rejects those at request time as ``deployment_misconfigured`` (500),
but /readyz happily reports the deployment as healthy.  This constraint
encodes the pair rule at the DB level so such rows can't exist.

`azure_foundry` accepts either provider (Foundry hosts both
OpenAI-shape and Anthropic-shape models).  The two `_direct` styles
require a matching provider.

Revision ID: e8b2d34c57f9
Revises: d5a1f7c20a18
Create Date: 2026-04-26 16:00:00.000000

"""
from alembic import op


revision = 'e8b2d34c57f9'
down_revision = 'd5a1f7c20a18'
branch_labels = None
depends_on = None


_PAIR_CONSTRAINT_SQL = (
    "(endpoint_style != 'openai_direct' OR provider = 'openai') AND "
    "(endpoint_style != 'anthropic_direct' OR provider = 'anthropic')"
)


def upgrade() -> None:
    op.create_check_constraint(
        "ck_model_deployments_provider_style_pair",
        "model_deployments",
        _PAIR_CONSTRAINT_SQL,
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_model_deployments_provider_style_pair",
        "model_deployments",
        type_="check",
    )
