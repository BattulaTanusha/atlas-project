import asyncio
import sys
import time
from types import SimpleNamespace

import httpx

from atlas.mcp_server.app import (
    IntrospectionTokenVerifier,
    _write_authorizer_from_env,
)


def test_write_authorizer_is_default_deny_and_loads_only_configured_factory(
    monkeypatch,
):
    monkeypatch.delenv("ATLAS_MCP_WRITE_AUTHORIZER_FACTORY", raising=False)
    assert _write_authorizer_from_env() is None

    monkeypatch.setitem(
        sys.modules,
        "approved_test_authorizer",
        SimpleNamespace(factory=lambda: lambda _principal, _ticket, _text, _key: True),
    )
    monkeypatch.setenv(
        "ATLAS_MCP_WRITE_AUTHORIZER_FACTORY",
        "approved_test_authorizer:factory",
    )
    authorizer = _write_authorizer_from_env()
    assert authorizer is not None
    assert authorizer(None, "T-1042", "approved", "idempotency-key")


def test_introspection_verifier_checks_active_issuer_audience_expiry_and_scopes():
    now = int(time.time())
    payloads = {
        "valid": {
            "active": True,
            "iss": "https://identity.example.test/",
            "aud": ["https://atlas.example.test/mcp"],
            "client_id": "atlas-reader",
            "sub": "service-account-7",
            "scope": "kb:read tickets:read",
            "exp": now + 60,
        },
        "expired": {
            "active": True,
            "iss": "https://identity.example.test",
            "aud": "https://atlas.example.test/mcp",
            "client_id": "atlas-reader",
            "scope": "kb:read",
            "exp": now - 1,
        },
        "wrong-issuer": {
            "active": True,
            "iss": "https://untrusted.example",
            "aud": "https://atlas.example.test/mcp",
            "client_id": "atlas-reader",
            "scope": "kb:read",
            "exp": now + 60,
        },
        "wrong-audience": {
            "active": True,
            "iss": "https://identity.example.test",
            "aud": "https://other.example.test/mcp",
            "client_id": "atlas-reader",
            "scope": "kb:read",
            "exp": now + 60,
        },
        "inactive": {"active": False},
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == "https://identity.example.test/introspect"
        assert request.headers["authorization"].startswith("Basic ")
        token = request.content.decode().split("=", 1)[1]
        return httpx.Response(200, json=payloads[token])

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            verifier = IntrospectionTokenVerifier(
                client,
                introspection_url="https://identity.example.test/introspect",
                issuer_url="https://identity.example.test",
                audience="https://atlas.example.test/mcp",
                client_id="atlas-introspection-client",
                client_secret="test-only-secret",
            )
            valid = await verifier.verify_token("valid")
            assert valid is not None
            assert valid.client_id == "atlas-reader"
            assert valid.scopes == ["kb:read", "tickets:read"]
            assert valid.resource == "https://atlas.example.test/mcp"
            for token in ("expired", "wrong-issuer", "wrong-audience", "inactive"):
                assert await verifier.verify_token(token) is None

    asyncio.run(run())
