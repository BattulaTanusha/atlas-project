import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from atlas.agent.mcp_client import MCP_SERVER_TOOL_ALLOWLIST, pinned
from atlas.agent.mcp_settings import MCPClientSettings
from atlas.api.app import create_app as _create_app
from atlas.api.schemas import IngestRequest
from atlas.ingest import IngestSettings
from atlas.ingest.schemas import CorpusRecord
from atlas.rag.settings import RAGSettings

_API_TOKEN = "app-test-token"


def create_app(*args, **kwargs):
    kwargs.setdefault("bearer_token", _API_TOKEN)
    return _create_app(*args, **kwargs)


def authenticated_client(app):
    return TestClient(
        app,
        headers={"Authorization": f"Bearer {_API_TOKEN}"},
    )


def _write_mcp_test_pins(path, definitions):
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "tools": {tool.name: pinned(tool) for tool in definitions},
            },
            sort_keys=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def _mcp_test_definitions():
    return tuple(
        SimpleNamespace(
            name=name,
            description=f"Approved {name} capability.",
            input_schema={"type": "object", "properties": {}},
        )
        for name in sorted(MCP_SERVER_TOOL_ALLOWLIST)
    )


def test_ingest_and_documents_are_validated_and_bounded():
    active = 0
    peak_active = 0
    calls: dict[str, int] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak_active
        active += 1
        peak_active = max(peak_active, active)
        try:
            assert request.headers["Authorization"] == "Bearer test-token"
            await asyncio.sleep(0.01)
            path = request.url.path
            calls[path] = calls.get(path, 0) + 1
            if path == "/tickets/a" and calls[path] == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            ticket_id = 1 if path == "/tickets/a" else 2
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": ticket_id,
                            "title": f"Ticket {ticket_id}",
                            "priority": "high",
                        }
                    ],
                    "next_page": None,
                },
            )
        finally:
            active -= 1

    settings = IngestSettings(
        api_base_url="https://upstream.example",
        api_token="test-token",
        api_retries=1,
        max_concurrency=1,
    )
    app = create_app(settings, transport=httpx.MockTransport(handler))

    with authenticated_client(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        response = client.post(
            "/ingest",
            json={"endpoints": ["/tickets/a", "/tickets/b"]},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["records_stored"] == 2
        assert body["retries"] == 1
        assert body["complete"] is True
        assert body["quality_gate_passed"] is True
        assert peak_active == 1

        documents = client.get("/documents", params={"limit": 1})
        assert documents.status_code == 200
        assert documents.json()["total"] == 2
        assert documents.json()["items"][0]["kind"] == "ticket"

        schema = client.get("/openapi.json").json()
        assert "/health" in schema["paths"]
        assert "/ingest" in schema["paths"]
        assert "/documents" in schema["paths"]
        assert schema["paths"]["/ingest"]["post"]["requestBody"]


def test_shared_document_routes_require_authentication():
    with TestClient(create_app(IngestSettings())) as client:
        ingest = client.post("/ingest", json={})
        documents = client.get("/documents")
        summarize = client.post(
            "/summarize",
            json={"text": "A valid text sample for summarization."},
        )

    assert ingest.status_code == 401
    assert documents.status_code == 401
    assert summarize.status_code == 401


def test_document_reads_and_summaries_obey_owner_scope():
    app = create_app(
        IngestSettings(),
        bearer_token=None,
        rag_settings=RAGSettings(
            token_owner_scopes=(("owner-a-token", ("owner-a",)),),
        ),
    )
    headers = {"Authorization": "Bearer owner-a-token"}

    with TestClient(app, headers=headers) as client:
        app.state.documents.update(
            {
                "ticket:1": CorpusRecord(
                    id="ticket:1",
                    source="csv",
                    kind="ticket",
                    title="Owner A ticket",
                    text="Owner A's private ticket.",
                    metadata={"owner": "owner-a"},
                ),
                "ticket:2": CorpusRecord(
                    id="ticket:2",
                    source="csv",
                    kind="ticket",
                    title="Owner B ticket",
                    text="Owner B's private ticket.",
                    metadata={"owner": "owner-b"},
                ),
            }
        )
        documents = client.get("/documents")
        summary = client.post(
            "/summarize",
            json={"document_id": "ticket:2"},
        )

    assert documents.status_code == 200
    assert documents.json()["total"] == 1
    assert documents.json()["items"][0]["id"] == "ticket:1"
    assert summary.status_code == 404


def test_concurrency_limit_is_shared_between_requests():
    active = 0
    peak_active = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak_active
        active += 1
        peak_active = max(peak_active, active)
        try:
            await asyncio.sleep(0.01)
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": int(request.url.params["page"]),
                            "title": "Shared request cap",
                            "priority": "medium",
                        }
                    ],
                    "next_page": None,
                },
            )
        finally:
            active -= 1

    app = create_app(
        IngestSettings(
            api_base_url="https://upstream.example",
            max_concurrency=1,
        ),
        transport=httpx.MockTransport(handler),
    )

    async def send_requests() -> list[httpx.Response]:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://atlas.test",
                headers={"Authorization": f"Bearer {_API_TOKEN}"},
            ) as client:
                return await asyncio.gather(
                    client.post("/ingest", json={}),
                    client.post("/ingest", json={}),
                )

    responses = asyncio.run(send_requests())
    assert [response.status_code for response in responses] == [200, 200]
    assert peak_active == 1


def test_ingest_without_upstream_is_unavailable():
    with authenticated_client(create_app(IngestSettings())) as client:
        response = client.post("/ingest", json={})
    assert response.status_code == 503


def test_mcp_client_is_owned_by_application_lifespan(tmp_path, monkeypatch):
    definitions = _mcp_test_definitions()

    class LifecycleClient:
        closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            self.closed = True

        async def list_tools(self):
            return SimpleNamespace(tools=definitions)

    remote = LifecycleClient()
    monkeypatch.setattr("atlas.api.app.Client", lambda *_args, **_kwargs: remote)
    monkeypatch.setattr(
        "atlas.api.app.streamable_http_client",
        lambda *_args, **_kwargs: object(),
    )
    pins_path = tmp_path / "pins.json"
    _write_mcp_test_pins(pins_path, definitions)
    app = create_app(
        IngestSettings(),
        mcp_settings=MCPClientSettings(
            url="http://127.0.0.1:3001/mcp",
            reader_token="reader-test-token",
            pins_path=pins_path,
        ),
        telemetry_path=tmp_path / "telemetry.jsonl",
        agent_checkpoint_db=tmp_path / "checkpoints.sqlite3",
    )

    with authenticated_client(app):
        assert app.state.mcp_client is remote
        assert not remote.closed

    assert remote.closed


@pytest.mark.parametrize("mutation", ["description", "schema"])
def test_mcp_startup_fails_closed_and_closes_client_on_pin_change(
    tmp_path, monkeypatch, mutation
):
    definitions = list(_mcp_test_definitions())
    pins_path = tmp_path / "pins.json"
    _write_mcp_test_pins(pins_path, definitions)
    if mutation == "description":
        definitions[0].description += " Changed without review."
    else:
        definitions[0].input_schema["properties"]["new_field"] = {"type": "string"}

    class LifecycleClient:
        closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            self.closed = True

        async def list_tools(self):
            return SimpleNamespace(tools=definitions)

    remote = LifecycleClient()
    monkeypatch.setattr("atlas.api.app.Client", lambda *_args, **_kwargs: remote)
    monkeypatch.setattr(
        "atlas.api.app.streamable_http_client",
        lambda *_args, **_kwargs: object(),
    )
    app = create_app(
        IngestSettings(),
        mcp_settings=MCPClientSettings(
            url="http://127.0.0.1:3001/mcp",
            reader_token="reader-test-token",
            pins_path=pins_path,
        ),
        telemetry_path=tmp_path / "telemetry.jsonl",
        agent_checkpoint_db=tmp_path / "checkpoints.sqlite3",
    )

    with pytest.raises(RuntimeError, match="tool-pin verification failed"):
        with authenticated_client(app):
            pytest.fail("Application startup accepted a modified MCP tool")
    assert remote.closed


def test_ingest_rejects_non_local_or_traversing_endpoint_paths():
    with pytest.raises(ValueError, match="absolute paths"):
        IngestRequest(endpoints=["https://other.example/tickets"])
    with pytest.raises(ValueError, match="absolute paths"):
        IngestRequest(endpoints=["/../admin"])


def test_invalid_request_and_pagination_are_validated():
    with authenticated_client(create_app(IngestSettings())) as client:
        invalid_body = client.post("/ingest", json={"endpoints": []})
        invalid_query = client.get("/documents?limit=0")
    assert invalid_body.status_code == 422
    assert invalid_query.status_code == 422


def test_cors_allows_local_vite_origins_and_rejects_unknown_origins():
    with authenticated_client(create_app(IngestSettings())) as client:
        preflight = client.options(
            "/ingest",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        disallowed = client.get(
            "/documents",
            headers={"Origin": "https://untrusted.example"},
        )

    assert preflight.status_code == 200
    assert (
        preflight.headers["access-control-allow-origin"]
        == "http://localhost:5173"
    )
    assert "POST" in preflight.headers["access-control-allow-methods"]
    assert "content-type" in preflight.headers[
        "access-control-allow-headers"
    ].lower()
    assert "access-control-allow-origin" not in disallowed.headers


def test_quality_gate_failure_does_not_store_records():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "items": [{"id": "invalid", "title": "Bad ticket", "priority": "high"}],
                "next_page": None,
            },
        )

    settings = IngestSettings(api_base_url="https://upstream.example")
    with authenticated_client(
        create_app(settings, transport=httpx.MockTransport(handler))
    ) as client:
        response = client.post("/ingest", json={})
        documents = client.get("/documents")

    assert response.status_code == 409
    assert response.json()["quality_gate_passed"] is False
    assert response.json()["records_stored"] == 0
    assert documents.json()["total"] == 0


def test_non_retryable_upstream_error_is_reported_as_bad_gateway():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400)

    settings = IngestSettings(api_base_url="https://upstream.example")
    with authenticated_client(
        create_app(settings, transport=httpx.MockTransport(handler))
    ) as client:
        response = client.post("/ingest", json={})
    assert response.status_code == 502


def test_exhausted_upstream_retries_return_incomplete_result():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    settings = IngestSettings(
        api_base_url="https://upstream.example",
        api_retries=0,
    )
    with authenticated_client(
        create_app(settings, transport=httpx.MockTransport(handler))
    ) as client:
        response = client.post("/ingest", json={})

    assert response.status_code == 200
    assert response.json()["complete"] is False
    assert response.json()["failed_pages"] == {"api": "endpoint 1, page 1"}
