from fastapi import APIRouter, Request
from ai_gateway.routes._handler import handle

router = APIRouter()

@router.post("/v1/chat/completions")
async def chat_completions(request: Request):
    return await handle(request, route_provider="openai", path_tail="/chat/completions")
