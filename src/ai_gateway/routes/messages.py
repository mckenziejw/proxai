from fastapi import APIRouter, Request
from ai_gateway.routes._handler import handle

router = APIRouter()

@router.post("/v1/messages")
async def messages(request: Request):
    return await handle(request, route_provider="anthropic", path_tail="/v1/messages")
