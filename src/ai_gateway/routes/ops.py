import json
import logging
import os
from fastapi import APIRouter, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, generate_latest
from sqlalchemy import select, text
from ai_gateway.db import ModelDeployment
from ai_gateway.upstream.request_builder import validate_deployment

log = logging.getLogger(__name__)


def _metrics_registry():
    """Return the registry to scrape.  In multiprocess mode (production
    with `uvicorn --workers N`), prometheus_client writes per-process
    files under PROMETHEUS_MULTIPROC_DIR; we have to instantiate a
    fresh CollectorRegistry on every scrape and let MultiProcessCollector
    aggregate the files.  Without this each scrape only saw the metrics
    of the worker it happened to land on."""
    if "PROMETHEUS_MULTIPROC_DIR" in os.environ:
        from prometheus_client import CollectorRegistry, multiprocess
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        return registry
    return REGISTRY

router = APIRouter()

@router.get("/healthz")
async def healthz():
    return {"status": "ok"}

@router.get("/readyz")
async def readyz(request: Request):
    try:
        async with request.app.state.db.session() as s:
            await s.execute(text("SELECT 1"))
            active = (await s.execute(
                select(ModelDeployment).where(ModelDeployment.active == True)  # noqa: E712
            )).scalars().all()
            if not active:
                return Response(
                    '{"status":"no active deployments"}',
                    status_code=503, media_type="application/json",
                )
            # Every active deployment must pass `validate_deployment`,
            # which exercises the same checks `build_upstream_request`
            # does at request time:
            #   - key_ref is loaded in upstream_keys
            #   - provider/endpoint_style is a compatible pair
            #   - azure_foundry has api_version set
            # DB CHECK constraints catch most of these for new rows, but
            # /readyz handles legacy rows, out-of-band SQL inserts, and
            # the missing-key case (which is a runtime config issue, not
            # a schema constraint).
            upstream_keys = request.app.state.upstream_keys
            failures: list[tuple[str, str]] = []  # (canonical, reason)
            for d in active:
                try:
                    validate_deployment(d, upstream_keys)
                except KeyError as exc:
                    failures.append((d.canonical, f"missing upstream key {exc}"))
                except ValueError as exc:
                    failures.append((d.canonical, str(exc)))
            if failures:
                # Pick the most user-actionable status string for the body.
                # Missing keys are an ops/secrets-file problem; the rest are
                # deployment-row config errors.
                kinds = {"missing upstream key": False, "config": False}
                for _, reason in failures:
                    if "missing upstream key" in reason:
                        kinds["missing upstream key"] = True
                    else:
                        kinds["config"] = True
                if kinds["missing upstream key"] and not kinds["config"]:
                    status = "missing_upstream_keys"
                else:
                    status = "deployment_misconfigured"
                log.warning(
                    "readyz: %d active deployment(s) failed validation: %s",
                    len(failures), failures,
                )
                return Response(
                    json.dumps({"status": status}),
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
    return Response(generate_latest(_metrics_registry()), media_type=CONTENT_TYPE_LATEST)
