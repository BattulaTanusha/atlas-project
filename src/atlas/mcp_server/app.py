"""Production Streamable HTTP entrypoint using OAuth token introspection."""

import asyncio
import importlib
import os
import time
from typing import Any

import httpx
import uvicorn
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings

from atlas.agents.crm import FakeCRM
from atlas.mcp_server.server import WriteAuthorizer, build_server
from atlas.observability import AtlasObservability, ObservabilityMiddleware
from atlas.rag.settings import RAGSettings
from atlas.rag.store import Store


class IntrospectionTokenVerifier(TokenVerifier):
    """Validate opaque bearer tokens with a configured OAuth introspection endpoint."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        introspection_url: str,
        issuer_url: str,
        audience: str,
        client_id: str,
        client_secret: str,
    ) -> None:
        self._client = client
        self._introspection_url = introspection_url
        self._issuer_url = issuer_url.rstrip("/")
        self._audience = audience
        self._client_id = client_id
        self._client_secret = client_secret

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            response = await self._client.post(
                self._introspection_url,
                data={"token": token},
                auth=(self._client_id, self._client_secret),
            )
            if response.status_code != 200:
                return None
            claims: Any = response.json()
        except (httpx.HTTPError, ValueError):
            return None

        if not isinstance(claims, dict) or claims.get("active") is not True:
            return None
        issuer = claims.get("iss")
        audience = claims.get("aud")
        audiences = (
            {audience}
            if isinstance(audience, str)
            else (
                set(audience)
                if isinstance(audience, list)
                and all(isinstance(item, str) for item in audience)
                else set()
            )
        )
        expires_at = claims.get("exp")
        client_id = claims.get("client_id")
        scopes = claims.get("scope", "")
        if isinstance(scopes, str):
            scope_values = scopes.split()
        elif isinstance(scopes, list) and all(isinstance(item, str) for item in scopes):
            scope_values = scopes
        else:
            return None
        if (
            not isinstance(issuer, str)
            or issuer.rstrip("/") != self._issuer_url
            or self._audience not in audiences
            or type(expires_at) is not int
            or expires_at <= int(time.time())
            or not isinstance(client_id, str)
            or not client_id.strip()
        ):
            return None
        return AccessToken(
            token=token,
            client_id=client_id.strip(),
            scopes=scope_values,
            expires_at=expires_at,
            resource=self._audience,
            subject=claims.get("sub") if isinstance(claims.get("sub"), str) else None,
        )


def _required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} must be configured for the MCP server.")
    return value


def _write_authorizer_from_env() -> WriteAuthorizer | None:
    factory_path = os.getenv("ATLAS_MCP_WRITE_AUTHORIZER_FACTORY", "").strip()
    if not factory_path:
        return None
    module_name, separator, factory_name = factory_path.partition(":")
    if not separator or not module_name or not factory_name:
        raise RuntimeError(
            "ATLAS_MCP_WRITE_AUTHORIZER_FACTORY must use module:factory syntax."
        )
    try:
        factory = getattr(importlib.import_module(module_name), factory_name)
        authorizer = factory()
    except Exception as error:
        raise RuntimeError("The configured MCP write authorizer is unavailable.") from error
    if not callable(authorizer):
        raise RuntimeError("The configured MCP write authorizer is invalid.")
    return authorizer


async def serve() -> None:
    issuer_url = _required_env("ATLAS_MCP_ISSUER_URL")
    introspection_url = _required_env("ATLAS_MCP_INTROSPECTION_URL")
    introspection_client_id = _required_env("ATLAS_MCP_INTROSPECTION_CLIENT_ID")
    introspection_client_secret = _required_env("ATLAS_MCP_INTROSPECTION_CLIENT_SECRET")
    resource_url = os.getenv(
        "ATLAS_MCP_RESOURCE_URL", "http://atlas-mcp:3001/mcp"
    ).strip()
    if not issuer_url.startswith("https://") or not introspection_url.startswith(
        "https://"
    ):
        raise RuntimeError("MCP issuer and introspection URLs must use HTTPS.")
    if not resource_url:
        raise RuntimeError("ATLAS_MCP_RESOURCE_URL must not be blank.")

    timeout = httpx.Timeout(5.0, connect=3.0)
    async with httpx.AsyncClient(timeout=timeout) as auth_client:
        verifier = IntrospectionTokenVerifier(
            auth_client,
            introspection_url=introspection_url,
            issuer_url=issuer_url,
            audience=resource_url,
            client_id=introspection_client_id,
            client_secret=introspection_client_secret,
        )
        auth_settings = AuthSettings(
            issuer_url=issuer_url,
            resource_server_url=resource_url,
            required_scopes=[],
            scopes_supported=["kb:read", "tickets:read", "tickets:write"],
            validate_token_resource=True,
        )
        server = build_server(
            Store(),
            FakeCRM(),
            rag_settings=RAGSettings.from_env(),
            allow_unscoped=False,
            token_verifier=verifier,
            auth_settings=auth_settings,
            write_authorizer=_write_authorizer_from_env(),
        )
        observability = AtlasObservability.from_env(service_name="atlas-mcp")
        traced_app = ObservabilityMiddleware(server.streamable_http_app(), observability)
        config = uvicorn.Config(
            traced_app,
            host=os.getenv("ATLAS_MCP_HOST", "0.0.0.0"),
            port=int(os.getenv("ATLAS_MCP_PORT", "3001")),
            log_level="info",
        )
        try:
            await uvicorn.Server(config).serve()
        finally:
            observability.shutdown()


def main() -> None:
    asyncio.run(serve())


if __name__ == "__main__":
    main()
