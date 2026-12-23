"""Authenticated aggregate observability metrics for the Atlas dashboard."""

from fastapi import APIRouter, Request

from atlas.api.chat_auth import authenticate_chat_request
from atlas.observability import AtlasObservability

router = APIRouter(tags=["observability"])


@router.get("/observability/metrics")
async def metrics_summary(request: Request) -> dict[str, object]:
    authenticate_chat_request(request)
    observability: AtlasObservability = request.app.state.observability
    return observability.metrics_snapshot()