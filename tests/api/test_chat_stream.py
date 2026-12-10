import asyncio
from collections.abc import AsyncGenerator, Sequence
from pathlib import Path

from fastapi.testclient import TestClient
from starlette.requests import Request

from atlas.api.app import create_app
from atlas.api.routes.chat import stream_chat
from atlas.api.schemas import ChatStreamIn
from atlas.ingest import IngestSettings
from atlas.ingest.schemas import CorpusRecord
from atlas.llm.contracts import ChatMessage
from atlas.llm.settings import LLMSettings
from atlas.prompts import prompt

TEST_BEARER_TOKEN = "test-team-token"


class ScriptedStream:
    model = "fake-stream"

    def __init__(self, *tokens: str, delay: float = 0) -> None:
        self.tokens = tokens
        self.delay = delay
        self.closed = False
        self.messages: Sequence[ChatMessage] = []
        self.options: tuple[int, float] | None = None

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int,
        temperature: float,
    ) -> AsyncGenerator[str, None]:
        self.messages = messages
        self.options = max_tokens, temperature
        try:
            for index, token in enumerate(self.tokens):
                if self.delay and index > 0:
                    await asyncio.sleep(self.delay)
                yield token
        finally:
            self.closed = True


def test_chat_stream_emits_status_tokens_and_done(tmp_path: Path) -> None:
    llm = ScriptedStream("The VPN", " is disconnecting.")
    app = create_app(
        IngestSettings(),
        stream_client=llm,
        llm_settings=LLMSettings(model="fake", max_output_tokens=64),
        telemetry_path=tmp_path / "telemetry.jsonl",
        bearer_token=TEST_BEARER_TOKEN,
    )

    with TestClient(app) as client:
        response = client.post(
            "/chat/stream",
            json={"message": "Why is the VPN disconnecting?"},
            headers={"Authorization": f"Bearer {TEST_BEARER_TOKEN}"},
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert response.headers["x-atlas-prompt-id"] == prompt("qa")[1]
    assert 'event: status\ndata: {"status": "started"}' in response.text
    assert 'event: token\ndata: {"text": "The VPN"}' in response.text
    assert 'event: token\ndata: {"text": " is disconnecting."}' in response.text
    assert 'event: done\ndata: {"status": "complete"}' in response.text
    assert llm.messages[-1]["content"] == "Why is the VPN disconnecting?"
    assert llm.options == (64, 0.2)
    assert llm.closed


def test_chat_stream_includes_document_context(tmp_path: Path) -> None:
    llm = ScriptedStream("Found the ticket.")
    app = create_app(
        IngestSettings(),
        stream_client=llm,
        llm_settings=LLMSettings(model="fake"),
        telemetry_path=tmp_path / "telemetry.jsonl",
        bearer_token=TEST_BEARER_TOKEN,
    )

    with TestClient(app) as client:
        app.state.documents["ticket:42"] = CorpusRecord(
            id="ticket:42",
            source="csv",
            kind="ticket",
            title="VPN down",
            text="The VPN disconnects every ten minutes.",
            metadata={},
        )
        response = client.post(
            "/chat/stream",
            json={"message": "Summarize this ticket", "document_id": "ticket:42"},
            headers={"Authorization": f"Bearer {TEST_BEARER_TOKEN}"},
        )

    assert response.status_code == 200
    assert "Title: VPN down" in llm.messages[1]["content"]
    assert "disconnects every ten minutes" in llm.messages[1]["content"]


def test_chat_stream_reports_mid_stream_timeout(tmp_path: Path) -> None:
    llm = ScriptedStream("Partial answer", "Never arrives", delay=0.02)
    app = create_app(
        IngestSettings(),
        stream_client=llm,
        llm_settings=LLMSettings(model="fake", timeout_seconds=0.01),
        telemetry_path=tmp_path / "telemetry.jsonl",
        bearer_token=TEST_BEARER_TOKEN,
    )

    with TestClient(app) as client:
        response = client.post(
            "/chat/stream",
            json={"message": "Give me a streamed answer"},
            headers={"Authorization": f"Bearer {TEST_BEARER_TOKEN}"},
        )

    assert response.status_code == 200
    assert "Partial answer" in response.text
    assert '"kind": "timeout"' in response.text
    assert "event: done" not in response.text


def test_chat_stream_validates_request_and_provider_configuration(
    tmp_path: Path,
) -> None:
    app = create_app(
        IngestSettings(),
        llm_settings=LLMSettings(model="fake"),
        telemetry_path=tmp_path / "telemetry.jsonl",
        bearer_token=TEST_BEARER_TOKEN,
    )

    with TestClient(app) as client:
        invalid = client.post("/chat/stream", json={"message": "hi"})
        unauthenticated = client.post(
            "/chat/stream",
            json={"message": "Give me an answer"},
        )
        incorrect_token = client.post(
            "/chat/stream",
            json={"message": "Give me an answer"},
            headers={"Authorization": "Bearer incorrect-token"},
        )
        unavailable = client.post(
            "/chat/stream",
            json={"message": "Give me an answer"},
            headers={"Authorization": f"Bearer {TEST_BEARER_TOKEN}"},
        )
        schema = client.get("/openapi.json").json()

    assert invalid.status_code == 422
    assert unauthenticated.status_code == 401
    assert unauthenticated.headers["www-authenticate"] == "Bearer"
    assert incorrect_token.status_code == 401
    assert unavailable.status_code == 503
    assert "/chat/stream" in schema["paths"]
    assert (
        schema["paths"]["/chat/stream"]["post"]["responses"]["200"]["content"][
            "text/event-stream"
        ]
    )


def test_chat_stream_disconnect_closes_provider_stream(tmp_path: Path) -> None:
    llm = ScriptedStream("partial answer", "more text")
    app = create_app(
        IngestSettings(),
        stream_client=llm,
        llm_settings=LLMSettings(model="fake"),
        telemetry_path=tmp_path / "telemetry.jsonl",
        bearer_token=TEST_BEARER_TOKEN,
    )

    async def run() -> None:
        async with app.router.lifespan_context(app):
            request = Request(
                {
                    "type": "http",
                    "method": "POST",
                    "path": "/chat/stream",
                    "headers": [],
                    "app": app,
                }
            )
            request.scope["headers"] = [
                (b"authorization", f"Bearer {TEST_BEARER_TOKEN}".encode())
            ]
            response = await stream_chat(
                ChatStreamIn(message="Stop this streamed answer"),
                request,
            )
            iterator = response.body_iterator
            assert (await anext(iterator)).startswith("event: status")
            assert (await anext(iterator)).startswith("event: token")
            await iterator.aclose()

    asyncio.run(run())
    assert llm.closed
