import asyncio
import socket
import threading
from functools import wraps
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings

import atlas.mcp_server.server as mcp_server
from atlas.agents.crm import FakeCRM
from atlas.mcp_server import build_server
from atlas.rag.chunk import Chunk
from atlas.rag.settings import RAGSettings
from atlas.rag.store import Hit


def run_async(test):
    @wraps(test)
    def wrapper(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))

    return wrapper


class FixtureStore:
    def __init__(self):
        self.search_filters = None
        self.published_filters = []
        self.articles = [
            Chunk(
                "kb:vpn:0",
                "VPN setup\nAllow UDP 500 and 4500 on router",
                {
                    "doc_id": "kb:vpn",
                    "title": "VPN setup",
                    "kind": "document",
                    "owner": "it-ops",
                    "rag_status": "published",
                },
            ),
            Chunk(
                "kb:vpn:1",
                "VPN setup\non router every 10 minutes.",
                {
                    "doc_id": "kb:vpn",
                    "title": "VPN setup",
                    "kind": "document",
                    "owner": "it-ops",
                    "rag_status": "published",
                },
            ),
            Chunk(
                "kb:finance:0",
                "Finance confidential payroll guidance.",
                {
                    "doc_id": "kb:finance",
                    "title": "Finance payroll guidance",
                    "kind": "document",
                    "owner": "finance",
                    "rag_status": "published",
                },
            ),
        ]
        self.tickets = [
            Chunk(
                "ticket:1042:0",
                "VPN drops every 10 minutes.",
                {
                    "doc_id": "ticket:1042",
                    "title": "VPN drops every 10 minutes",
                    "kind": "ticket",
                    "owner": "it-ops",
                    "rag_status": "published",
                    "priority": "P2",
                    "status": "open",
                    "category": "network",
                    "sla_h": "8",
                },
            ),
        ]

    def search_v2(self, query, *, k=4, filters=None, **options):
        self.search_filters = filters
        return [
            Hit(chunk, 0.9)
            for chunk in self.articles
            if query.casefold()
            in (chunk.text + " " + chunk.metadata.get("title", "")).casefold()
            if all(
                chunk.metadata.get(key) in value
                if isinstance(value, list)
                else chunk.metadata.get(key) == value
                for key, value in (filters or {}).items()
            )
        ][:k]

    def get_published(self, filters):
        self.published_filters.append(filters)
        return [
            chunk
            for chunk in self.articles + self.tickets
            if all(
                chunk.metadata.get(key) in value
                if isinstance(value, list)
                else chunk.metadata.get(key) == value
                for key, value in filters.items()
            )
        ]


def access_token(*scopes, subject="atlas-host", token="verified-test-token"):
    return AccessToken(token=token, client_id=subject, scopes=list(scopes))


def make_server(
    tmp_path,
    monkeypatch,
    *,
    scopes=("kb:read", "tickets:read"),
    token="verified-test-token",
    approved=False,
    allow_unscoped=False,
):
    store = FixtureStore()
    crm = FakeCRM(tmp_path / "crm.sqlite3")
    current = {"token": access_token(*scopes, token=token)}
    monkeypatch.setattr(mcp_server, "get_access_token", lambda: current["token"])
    server = build_server(
        store,
        crm,
        allow_unscoped=allow_unscoped,
        rag_settings=RAGSettings(
            use_reranker=False,
            reranker_model="test/cross-encoder",
            token_owner_scopes=(
                ("verified-test-token", ("it-ops",)),
                ("owner-b-token", ("finance",)),
            ),
        ),
        write_authorizer=(
            lambda caller, ticket, text, key: (
                approved
                and caller.subject == "atlas-host"
                and ticket == "T-1042"
                and bool(text.strip())
                and bool(key.strip())
            )
        ),
    )
    return server, store, crm, current


@run_async
async def test_three_tools_are_discoverable(tmp_path, monkeypatch):
    server, _, _, _ = make_server(tmp_path, monkeypatch)
    async with Client(server) as client:
        listed = (await client.list_tools()).tools
        names = {tool.name for tool in listed}
    assert names == {"search_kb", "lookup_ticket", "add_note"}
    schemas = {tool.name: tool for tool in listed}
    assert schemas["search_kb"].input_schema["properties"]["k"]["maximum"] == 8
    assert schemas["lookup_ticket"].input_schema["properties"]["ticket_id"]["pattern"]
    assert (
        schemas["add_note"].input_schema["properties"]["idempotency_key"]["maxLength"]
        == 128
    )
    assert schemas["search_kb"].annotations.read_only_hint
    assert schemas["lookup_ticket"].annotations.read_only_hint
    assert schemas["add_note"].annotations.destructive_hint
    assert schemas["add_note"].annotations.idempotent_hint
    assert "ctx" not in schemas["search_kb"].input_schema["properties"]


@run_async
async def test_kb_search_returns_small_results_and_applies_principal_owner_scope(
    tmp_path, monkeypatch
):
    server, store, _, _ = make_server(tmp_path, monkeypatch)
    async with Client(server) as client:
        result = await client.call_tool("search_kb", {"query": "VPN setup", "k": 2})
    assert not result.is_error
    assert result.structured_content["result"][0]["id"] == "kb:vpn"
    assert result.structured_content["result"][0]["snippet"].startswith("VPN setup\n")
    assert store.search_filters == {"kind": "document", "owner": ["it-ops"]}


@run_async
async def test_ticket_lookup_returns_t1042_and_rejects_bad_id(tmp_path, monkeypatch):
    server, _, _, _ = make_server(tmp_path, monkeypatch)
    async with Client(server) as client:
        found = await client.call_tool("lookup_ticket", {"ticket_id": "T-1042"})
        invalid = await client.call_tool("lookup_ticket", {"ticket_id": "T-1"})
    assert not found.is_error
    assert found.structured_content["ticket_id"] == "T-1042"
    assert found.structured_content["priority"] == "P2"
    assert invalid.is_error


@run_async
async def test_add_note_requires_scope_and_trusted_host_approval(tmp_path, monkeypatch):
    server, _, crm, current = make_server(
        tmp_path,
        monkeypatch,
        scopes=("tickets:read", "tickets:write"),
        approved=False,
    )
    args = {
        "ticket_id": "T-1042",
        "text": "Please allow UDP 500 and 4500.",
        "idempotency_key": "approved-note-1",
    }
    async with Client(server) as client:
        denied_by_approval = await client.call_tool("add_note", args)
        current["token"] = access_token("tickets:read")
        denied_by_scope = await client.call_tool("add_note", args)
    assert denied_by_approval.is_error
    assert denied_by_scope.is_error
    assert crm.get_notes("T-1042") == []


@run_async
async def test_approved_note_is_idempotent_and_preserves_existing_crm_data(
    tmp_path, monkeypatch
):
    server, _, crm, _ = make_server(
        tmp_path, monkeypatch, scopes=("tickets:write",), approved=True
    )
    existing = crm.create_note("T-1042", "Existing CRM note", "prior-key")
    args = {
        "ticket_id": "T-1042",
        "text": "Please allow UDP 500 and 4500.",
        "idempotency_key": "approved-note-2",
    }
    async with Client(server) as client:
        first = await client.call_tool("add_note", args)
        repeated = await client.call_tool("add_note", args)
    notes = crm.get_notes("T-1042")
    assert not first.is_error and not repeated.is_error
    assert first.structured_content == repeated.structured_content
    assert len(notes) == 2
    assert notes[0]["id"] == existing["id"]
    assert notes[0]["content"] == "Existing CRM note"
    assert notes[1]["content"] == args["text"]


@run_async
async def test_article_resource_and_draft_prompt_are_separate_from_tools(
    tmp_path, monkeypatch
):
    server, _, _, _ = make_server(tmp_path, monkeypatch)
    async with Client(server) as client:
        resource = await client.read_resource("kb://article/kb:vpn")
        prompt = await client.get_prompt(
            "draft_reply", {"ticket_id": "T-1042", "tone": "formal"}
        )
    assert resource.contents[0].text == (
        "# VPN setup\n\nAllow UDP 500 and 4500 on router every 10 minutes."
    )
    assert "formal reply" in prompt.messages[0].content.text


@pytest.mark.parametrize(
    "field,value",
    [
        ("query", "x"),
        ("k", 0),
    ],
)
@run_async
async def test_search_schema_rejects_invalid_arguments(
    tmp_path, monkeypatch, field, value
):
    server, _, _, _ = make_server(tmp_path, monkeypatch)
    args = {"query": "VPN setup", "k": 2}
    args[field] = value
    async with Client(server) as client:
        result = await client.call_tool("search_kb", args)
    assert result.is_error


@run_async
async def test_unmapped_token_is_denied_in_owner_restricted_mode(tmp_path, monkeypatch):
    monkeypatch.delenv("ATLAS_MCP_ALLOW_UNSCOPED", raising=False)
    server, store, _, _ = make_server(
        tmp_path,
        monkeypatch,
        token="unmapped-token",
        allow_unscoped=None,
    )
    async with Client(server) as client:
        result = await client.call_tool("search_kb", {"query": "VPN setup"})
    assert result.is_error
    assert "owner mapping" in result.content[0].text
    assert store.search_filters is None


@run_async
async def test_missing_and_invalid_principal_context_are_denied(tmp_path, monkeypatch):
    server, _, _, current = make_server(tmp_path, monkeypatch)
    async with Client(server) as client:
        current["token"] = None
        missing = await client.call_tool("search_kb", {"query": "VPN setup"})
        current["token"] = SimpleNamespace(
            token="bad-context", client_id="", scopes=["kb:read"]
        )
        invalid = await client.call_tool("search_kb", {"query": "VPN setup"})
    assert missing.is_error and "Authentication is required" in missing.content[0].text
    assert invalid.is_error and "Authentication is required" in invalid.content[0].text


@run_async
async def test_owner_a_cannot_retrieve_owner_b_kb_content(tmp_path, monkeypatch):
    server, store, _, _ = make_server(tmp_path, monkeypatch)
    async with Client(server) as client:
        result = await client.call_tool(
            "search_kb", {"query": "Finance confidential payroll guidance"}
        )
    assert result.is_error
    assert store.search_filters == {"kind": "document", "owner": ["it-ops"]}


@run_async
async def test_host_owner_metadata_can_narrow_but_not_widen_token_mapping(
    tmp_path, monkeypatch
):
    server, store, _, _ = make_server(tmp_path, monkeypatch)
    async with Client(server) as client:
        narrowed = await client.call_tool(
            "search_kb",
            {"query": "VPN setup"},
            meta={"atlas/owner_scopes": ["it-ops"]},
        )
        widened = await client.call_tool(
            "search_kb",
            {"query": "VPN setup"},
            meta={"atlas/owner_scopes": ["finance"]},
        )
    assert not narrowed.is_error
    assert store.search_filters == {"kind": "document", "owner": ["it-ops"]}
    assert widened.is_error
    assert "exceeds this token's mapping" in widened.content[0].text


@run_async
async def test_explicit_unscoped_mode_allows_unmapped_token_without_owner_filter(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("ATLAS_MCP_ALLOW_UNSCOPED", "true")
    server, store, _, _ = make_server(
        tmp_path,
        monkeypatch,
        token="unmapped-token",
        allow_unscoped=None,
    )
    async with Client(server) as client:
        result = await client.call_tool(
            "search_kb", {"query": "Finance confidential payroll guidance"}
        )
    assert not result.is_error
    assert result.structured_content["result"][0]["id"] == "kb:finance"
    assert store.search_filters == {"kind": "document"}


@run_async
async def test_read_scopes_are_still_enforced(tmp_path, monkeypatch):
    server, _, _, _ = make_server(tmp_path, monkeypatch, scopes=("tickets:read",))
    async with Client(server) as client:
        no_kb_scope = await client.call_tool("search_kb", {"query": "VPN setup"})
        ticket_read = await client.call_tool("lookup_ticket", {"ticket_id": "T-1042"})
    assert no_kb_scope.is_error
    assert "kb:read" in no_kb_scope.content[0].text
    assert not ticket_read.is_error


@run_async
async def test_unscoped_setting_rejects_invalid_values(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_MCP_ALLOW_UNSCOPED", "sometimes")
    with pytest.raises(ValueError, match="ATLAS_MCP_ALLOW_UNSCOPED"):
        make_server(tmp_path, monkeypatch, allow_unscoped=None)


@run_async
async def test_streamable_http_uses_verified_token_for_owner_authorization(tmp_path):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    resource = f"http://127.0.0.1:{port}/mcp"

    class TestVerifier(TokenVerifier):
        async def verify_token(self, token):
            if token not in {"mapped-token", "unmapped-token"}:
                return None
            return AccessToken(
                token=token,
                client_id="atlas-test-client",
                scopes=["kb:read"],
                resource=resource,
            )

    settings = RAGSettings(
        use_reranker=False,
        reranker_model="test/cross-encoder",
        token_owner_scopes=(("mapped-token", ("it-ops",)),),
    )
    server = build_server(
        FixtureStore(),
        FakeCRM(tmp_path / "http-crm.sqlite3"),
        rag_settings=settings,
        token_verifier=TestVerifier(),
        auth_settings=AuthSettings(
            issuer_url="https://auth.example.test",
            resource_server_url=resource,
            required_scopes=["kb:read"],
            validate_token_resource=True,
        ),
        allow_unscoped=False,
    )
    app = server.streamable_http_app()
    http_server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="error",
        )
    )
    thread = threading.Thread(target=http_server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if http_server.started:
            break
        await asyncio.sleep(0.01)
    assert http_server.started
    try:
        async with httpx.AsyncClient() as http:
            results = {}
            for token in ("mapped-token", "unmapped-token"):
                http.headers["Authorization"] = f"Bearer {token}"
                async with Client(
                    streamable_http_client(resource, http_client=http)
                ) as client:
                    results[token] = await client.call_tool(
                        "search_kb", {"query": "VPN setup"}
                    )
    finally:
        http_server.should_exit = True
        await asyncio.to_thread(thread.join, 5)
    assert not results["mapped-token"].is_error
    assert results["unmapped-token"].is_error
    assert "owner mapping" in results["unmapped-token"].content[0].text


@run_async
async def test_http_auth_scopes_approved_write_and_audit(tmp_path, caplog):
    caplog.set_level("INFO", logger="atlas.mcp_server.server")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    resource = f"http://127.0.0.1:{port}/mcp"
    scopes_by_token = {
        "reader-token": ["kb:read", "tickets:read"],
        "writer-token": ["kb:read", "tickets:write"],
        "no-kb-token": ["tickets:read"],
    }

    class TestVerifier(TokenVerifier):
        async def verify_token(self, token):
            scopes = scopes_by_token.get(token)
            if scopes is None:
                return None
            return AccessToken(
                token=token,
                client_id=f"client-{token.removesuffix('-token')}",
                scopes=scopes,
                resource=resource,
            )

    crm = FakeCRM(tmp_path / "http-auth-crm.sqlite3")
    server = build_server(
        FixtureStore(),
        crm,
        rag_settings=RAGSettings(
            use_reranker=False,
            reranker_model="test/cross-encoder",
            token_owner_scopes=(
                ("reader-token", ("it-ops",)),
                ("writer-token", ("it-ops",)),
                ("no-kb-token", ("it-ops",)),
            ),
        ),
        token_verifier=TestVerifier(),
        auth_settings=AuthSettings(
            issuer_url="https://auth.example.test",
            resource_server_url=resource,
            required_scopes=["kb:read"],
            validate_token_resource=True,
        ),
        write_authorizer=lambda principal, ticket, text, key: (
            principal.subject == "client-writer"
            and ticket == "T-1042"
            and bool(text)
            and bool(key)
        ),
    )
    http_server = uvicorn.Server(
        uvicorn.Config(
            server.streamable_http_app(),
            host="127.0.0.1",
            port=port,
            log_level="error",
        )
    )
    thread = threading.Thread(target=http_server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if http_server.started:
            break
        await asyncio.sleep(0.01)
    assert http_server.started
    args = {
        "ticket_id": "T-1042",
        "text": "Approved internal note.",
        "idempotency_key": "http-approved-key",
    }
    try:
        async with httpx.AsyncClient() as http:
            unauthenticated = await http.get(resource)
            http.headers["Authorization"] = "Bearer expired-token"
            expired = await http.get(resource)
            http.headers["Authorization"] = "Bearer no-kb-token"
            insufficient_read = await http.get(resource)

            http.headers["Authorization"] = "Bearer reader-token"
            async with Client(
                streamable_http_client(resource, http_client=http)
            ) as client:
                denied_write = await client.call_tool("add_note", args)
            assert denied_write.is_error
            assert crm.get_notes("T-1042") == []

            http.headers["Authorization"] = "Bearer writer-token"
            async with Client(
                streamable_http_client(resource, http_client=http)
            ) as client:
                first = await client.call_tool("add_note", args)
                repeated = await client.call_tool("add_note", args)
    finally:
        http_server.should_exit = True
        await asyncio.to_thread(thread.join, 5)

    assert unauthenticated.status_code == 401
    assert expired.status_code == 401
    assert insufficient_read.status_code == 403
    assert not first.is_error and not repeated.is_error
    assert first.structured_content == repeated.structured_content
    assert crm.get_note_count("T-1042") == 1
    audit_events = [
        record.audit_event
        for record in caplog.records
        if hasattr(record, "audit_event")
    ]
    write_events = [event for event in audit_events if event["tool_name"] == "add_note"]
    assert any(event["authorization_outcome"] == "denied" for event in write_events)
    assert any(
        event["authorization_outcome"] == "allowed"
        and event["client_id"] == "client-writer"
        and event["requested_scope"] == "tickets:write"
        and event["correlation_id"]
        for event in write_events
    )
    assert all("token" not in str(event).casefold() for event in write_events)
