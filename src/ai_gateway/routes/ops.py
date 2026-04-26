import json
import logging
from fastapi import APIRouter, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import select, text
from ai_gateway.db import ModelDeployment
from ai_gateway.db import session as db_session

log = logging.getLogger(__name__)

router = APIRouter()

@router.get("/healthz")
async def healthz():
    return {"status": "ok"}

@router.get("/readyz")
async def readyz(request: Request):
    try:
        async with db_session.session() as s:
            await s.execute(text("SELECT 1"))
            active = (await s.execute(
                select(ModelDeployment).where(ModelDeployment.active == True)  # noqa: E712
            )).scalars().all()
            if not active:
                return Response(
                    '{"status":"no active deployments"}',
                    status_code=503, media_type="application/json",
                )
            # Every active deployment's key_ref must be present in
            # app.state.upstream_keys, otherwise requests routed to that
            # deployment will 500 with misconfigured_key.  Check at /readyz
            # so load balancers don't black-hole traffic into a broken proxy.
            loaded = set(request.app.state.upstream_keys.keys())
            missing = sorted({d.key_ref for d in active if d.key_ref not in loaded})
            if missing:
                log.warning(
                    "readyz: active deployments reference unloaded upstream keys: %s",
                    missing,
                )
                return Response(
                    '{"status":"missing_upstream_keys"}',
                    status_code=503, media_type="application/json",
                )
            # azure_foundry deployments without api_version produce an
            # `?api-version=None` upstream URL that Foundry rejects.  The
            # CHECK constraint added in d5a1f7c20a18 prevents new such rows;
            # this guard catches legacy rows or out-of-band SQL inserts.
            azure_no_api_version = sorted({
                d.canonical for d in active
                if d.endpoint_style == "azure_foundry" and not d.api_version
            })
            if azure_no_api_version:
                log.warning(
                    "readyz: azure_foundry deployments missing api_version: %s",
                    azure_no_api_version,
                )
                return Response(
                    '{"status":"deployment_misconfigured"}',
                    status_code=503, media_type="application/json",
                )
            return {"status": "ready"}
    except Exception:
        # Full detail goes to logs; the response stays generic so unauthenticated
        # callers can't enumerate DB hostnames, ports, or driver internals.
        log.exception("readyz check failed")
        return Response(
            json.dumps({"status": "db_error", "error": "database unavailable"}),
            status_code=503, media_type="application/json",
        )

@router.get("/metrics")
async def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
