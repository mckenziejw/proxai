import json
import logging
from fastapi import APIRouter, Response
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
async def readyz():
    try:
        async with db_session.session() as s:
            await s.execute(text("SELECT 1"))
            row = (await s.execute(
                select(ModelDeployment).where(ModelDeployment.active == True).limit(1)  # noqa: E712
            )).scalar_one_or_none()
            if row is None:
                return Response('{"status":"no active deployments"}', status_code=503, media_type="application/json")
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
