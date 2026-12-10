"""Server-Sent Events chat endpoint."""

import asyncio
import hmac
import json
import logging
from collections.abc import AsyncGenerator
from contextlib import aclosing

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from openai import APIError, APITimeoutError

from atlas.api.schemas import ChatStreamIn
from atlas.ingest.schemas import CorpusRecord
from atlas.llm.contracts import ChatMessage, LLMProviderError, LLMStreamingClient
from atlas.llm.settings import LLMSettings
from atlas.prompts import prompt

logger = logging.getLogger(__name__)
router = APIRouter(tags=["chat"])

def _event(name: str, payload: dict[str, str]) -> str:
    return f"event: {name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post(
    "/chat/stream",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Server-Sent Events: status, token, done, and error",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        401: {"description": "A valid bearer token is required"},
        404: {"description": "The requested support document does not exist"},
        503: {"description": "Chat authentication or model provider is not configured"},
    },
)
async def stream_chat(body: ChatStreamIn, request: Request) -> StreamingResponse:
    expected_token: str | None = request.app.state.bearer_token
    if not expected_token:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Chat authentication is not configured; set ATLAS_BEARER_TOKEN",
        )

    scheme, separator, supplied_token = request.headers.get(
        "authorization", ""
    ).partition(" ")
    if (
        not separator
        or scheme.casefold() != "bearer"
        or not hmac.compare_digest(supplied_token, expected_token)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A valid bearer token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    llm: LLMStreamingClient | None = request.app.state.stream_llm
    if llm is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Streaming chat is not configured; set OPENAI_API_KEY",
        )

    system_prompt, prompt_id = prompt("qa")
    messages: list[ChatMessage] = [{"role": "system", "content": system_prompt}]
    if body.document_id is not None:
        async with request.app.state.documents_lock:
            record: CorpusRecord | None = request.app.state.documents.get(
                body.document_id
            )
        if record is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"document {body.document_id!r} not found",
            )
        context = f"Title: {record.title}\nContent: {record.text}"
        messages.append(
            {
                "role": "system",
                "content": f"Relevant support document:\n{context}",
            }
        )
    messages.append({"role": "user", "content": body.message})
    settings: LLMSettings = request.app.state.llm_settings

    async def events() -> AsyncGenerator[str, None]:
        yield _event("status", {"status": "started"})
        try:
            async with asyncio.timeout(settings.timeout_seconds):
                async with aclosing(
                    llm.stream(
                        messages,
                        max_tokens=settings.max_output_tokens,
                        temperature=0.2,
                    )
                ) as tokens:
                    async for token in tokens:
                        if token:
                            yield _event("token", {"text": token})
            yield _event("done", {"status": "complete"})
        except (TimeoutError, APITimeoutError):
            logger.warning("Streaming chat request timed out")
            yield _event(
                "error",
                {"kind": "timeout", "message": "The model request timed out."},
            )
        except (APIError, LLMProviderError):
            logger.exception("Streaming chat provider request failed")
            yield _event(
                "error",
                {
                    "kind": "server",
                    "message": "The model provider failed while streaming.",
                },
            )
        except Exception:
            logger.exception("Unexpected streaming chat failure")
            yield _event(
                "error",
                {
                    "kind": "server",
                    "message": "The answer stream failed before it completed.",
                },
            )

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "X-Atlas-Prompt-ID": prompt_id,
        },
    )
