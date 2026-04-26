from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Integer,
    LargeBinary, PrimaryKeyConstraint, SmallInteger, String, text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

class Base(DeclarativeBase):
    pass

TOKEN_KINDS = ("student", "dev", "service")
PROVIDERS = ("openai", "anthropic")
ENDPOINT_STYLES = ("azure_foundry", "openai_direct", "anthropic_direct")

class Token(Base):
    __tablename__ = "tokens"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('student', 'dev', 'service')",
            name="ck_tokens_kind",
        ),
        CheckConstraint("rpm_limit > 0", name="ck_tokens_rpm_limit_positive"),
        CheckConstraint("concurrency_limit > 0", name="ck_tokens_concurrency_limit_positive"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    course: Mapped[str | None] = mapped_column(String(200), nullable=True)
    rpm_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    concurrency_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    allowlist: Mapped[list["TokenModelAllowlist"]] = relationship(back_populates="token", cascade="all, delete-orphan")

class TokenModelAllowlist(Base):
    __tablename__ = "token_model_allowlist"
    __table_args__ = (PrimaryKeyConstraint("token_id", "model"),)

    token_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("tokens.id", ondelete="CASCADE"))
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    token: Mapped[Token] = relationship(back_populates="allowlist")

class ModelDeployment(Base):
    __tablename__ = "model_deployments"
    __table_args__ = (
        CheckConstraint(
            "provider IN ('openai', 'anthropic')",
            name="ck_model_deployments_provider",
        ),
        CheckConstraint(
            "endpoint_style IN ('azure_foundry', 'openai_direct', 'anthropic_direct')",
            name="ck_model_deployments_endpoint_style",
        ),
        CheckConstraint(
            "endpoint_style != 'azure_foundry' OR api_version IS NOT NULL",
            name="ck_model_deployments_azure_requires_api_version",
        ),
        # Pair rule: the two `_direct` styles require a matching provider;
        # azure_foundry accepts either provider (Foundry hosts both shapes).
        CheckConstraint(
            "(endpoint_style != 'openai_direct' OR provider = 'openai') AND "
            "(endpoint_style != 'anthropic_direct' OR provider = 'anthropic')",
            name="ck_model_deployments_provider_style_pair",
        ),
        # base_url is concatenated with the route's path_tail at request
        # time, so it must be a clean path prefix — no query string, no
        # fragment, no whitespace.  Full URL parsing
        # (`urlparse(...).netloc` etc.) lives in
        # `request_builder.validate_deployment()`.
        CheckConstraint(
            r"base_url ~ '^https?://[^?#[:space:]]+$'",
            name="ck_model_deployments_base_url_shape",
        ),
        # `canonical` and `key_ref` must be non-empty.  nullable=False
        # rejects NULL but accepts '', which would create an active
        # deployment row that matches no request and trips /readyz.
        CheckConstraint(
            "canonical <> ''",
            name="ck_model_deployments_canonical_nonempty",
        ),
        CheckConstraint(
            "key_ref <> ''",
            name="ck_model_deployments_key_ref_nonempty",
        ),
    )

    canonical: Mapped[str] = mapped_column(String(100), primary_key=True)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    endpoint_style: Mapped[str] = mapped_column(String(32), nullable=False)
    base_url: Mapped[str] = mapped_column(String(500), nullable=False)
    api_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    key_ref: Mapped[str] = mapped_column(String(100), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

class UsageEvent(Base):
    __tablename__ = "usage_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"), index=True)
    token_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True, index=True)
    subject: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    model_canonical: Mapped[str] = mapped_column(String(100), nullable=False)
    upstream_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    stream: Mapped[bool] = mapped_column(Boolean, nullable=False)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cache_read_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cache_write_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
