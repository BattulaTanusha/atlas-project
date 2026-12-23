# Atlas MCP Server

`build_server` exposes Atlas KB search, published-ticket lookup, an approved
CRM note operation, the `kb://article/{article_id}` resource, and the
`draft_reply` prompt. It reuses the existing RAG store and `FakeCRM`; it does
not connect to or alter the LangGraph workflows.

The host/deployment must supply the MCP SDK `TokenVerifier` and matching
`AuthSettings` for authenticated remote use. The default identity provider reads
only the SDK's verified access-token context. Required scopes are `kb:read`,
`tickets:read`, and `tickets:write`. Owner filters are looked up using the
verified token through the existing `RAGSettings.token_owner_scopes` mapping;
no owner or identity is accepted in tool arguments.

Owner authorization is fail-closed by default. An authenticated token without
a configured owner mapping cannot use KB search, ticket lookup, or the article
resource. `ATLAS_MCP_ALLOW_UNSCOPED=false` is the secure default. Set it to
`true` only for a deployment that intentionally serves shared, non-owner-
restricted content; authenticated callers still need the corresponding
`kb:read` or `tickets:read` scope. Mapped tokens remain restricted to their
configured owners in either mode. Invalid setting values prevent server
startup. The same setting can be passed explicitly as `allow_unscoped` to
`build_server`.

Writes fail closed unless a trusted `write_authorizer` callback approves the
canonical ticket ID, exact note text, and idempotency key. Production must
connect this callback to the host's approval record/service. Do not expose a
long-lived `tickets:write` credential directly to a model-facing client.

Example deployment wiring:

```python
from atlas.mcp_server import build_server
from atlas.rag.store import Store

server = build_server(
    Store(),
    token_verifier=deployment_token_verifier,
    auth_settings=deployment_auth_settings,
    write_authorizer=verify_host_approved_action,
)
server.run(transport="streamable-http", host="127.0.0.1", port=3001)
```

The verifier, audience/resource settings, and approval callback are intentionally
deployment-provided. No development token or production credential is embedded
in this package.

The production entrypoint (`python -m atlas.mcp_server.app`) uses OAuth token
introspection and requires `ATLAS_MCP_ISSUER_URL`,
`ATLAS_MCP_INTROSPECTION_URL`, `ATLAS_MCP_INTROSPECTION_CLIENT_ID`, and
`ATLAS_MCP_INTROSPECTION_CLIENT_SECRET`. Introspection responses must be active,
unexpired, issued by the configured issuer, and intended for the configured
resource audience. Issuer and introspection endpoints must use HTTPS. The
server denies access when these values are absent or validation fails. The
production entrypoint intentionally supplies no write authorizer, so `add_note`
remains denied unless `ATLAS_MCP_WRITE_AUTHORIZER_FACTORY` names a trusted
`module:factory` that returns the deployment's approval callback. The callback
uses the existing `build_server(write_authorizer=...)` contract; the module must
be part of the trusted deployment image and must validate the exact ticket,
text, and idempotency key against the host approval record.

## Atlas API client

The Atlas API can optionally connect to this server using Streamable HTTP. Set
`ATLAS_MCP_URL` and `ATLAS_MCP_READER_TOKEN` together, with optional
`ATLAS_MCP_CONNECTION_TIMEOUT_SECONDS` and `ATLAS_MCP_REQUEST_TIMEOUT_SECONDS`.
The connection is opened and closed with the API lifespan; when not configured,
the existing local retrieval tools remain in use.

The team workflow discovers MCP tools but exposes only `search_kb` to the
Researcher and `lookup_ticket` to the Researcher and Resolver. Calculator and
drafting remain local, and `add_note` is never exposed through this MCP client.
The authenticated Atlas principal must have an owner mapping. Its owner scope is
sent as MCP request metadata, not as a model-visible tool argument, and the MCP
server intersects it with the configured owner mapping for the reader token.
Consequently, the reader token must be mapped to every owner the API may serve;
an unmapped Atlas principal is denied when MCP is enabled. MCP writes remain
outside the agent integration and the existing approval gate remains unchanged.

### Docker Compose

The standalone service is opt-in so the existing Day 16 API/web stack remains
usable without enterprise credentials. Configure the OAuth introspection
variables and an owner mapping, then set the API's MCP URL to the internal
service address `http://atlas-mcp:3001/mcp` (never `localhost` between
containers). Start and wait for MCP health before starting the API and web
services:

```powershell
docker compose --profile enterprise-mcp up -d --wait atlas-mcp
docker compose --profile enterprise-mcp up -d api web
```

The MCP service exposes port 3001 only to the Compose network and shares the
API's state volume for the Chroma store. The API will not start with MCP enabled
until it authenticates and validates all reviewed pins.

The approved schema hashes are in the repository-root `pins.json`. To review a
candidate from the authenticated configured server, run
`uv run python -m atlas.agent.update_mcp_pins`. Inspect the proposed JSON, then
rerun with `--apply-reviewed` to write the pins. Normal application startup
never updates them.