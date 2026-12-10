# Atlas Copilot web client

The Vite, React, and TypeScript client provides the Atlas dashboard, typed
shared components, cached API data, and a token-streamed chat experience.

## Run locally

Start the API from the repository root in one terminal:

```powershell
uv run uvicorn atlas.api.app:app --reload --host 127.0.0.1 --port 8000
```

In another terminal, start the web client:

```powershell
cd web
npm install
npm run dev
```

By default, the browser sends requests to `/api` and Vite proxies them to
`http://127.0.0.1:8000`, removing the `/api` prefix. To use a different backend
address, set `ATLAS_API_PROXY_TARGET` before starting Vite, for example:

```powershell
$env:ATLAS_API_PROXY_TARGET = "http://127.0.0.1:8001"
npm run dev
```

Alternatively, set `VITE_API_URL` to the backend's direct base URL to bypass
the proxy. In that case the backend must allow the web origin through
`ATLAS_CORS_ORIGINS` (defaults include `http://localhost:5173` and
`http://127.0.0.1:5173`). Restart the relevant server after changing
environment variables.

### Optional backend configuration

The document list can load from the bundled sample data without additional
configuration. Ingestion fetches ticket data from an upstream service, so set
`ATLAS_API_BASE_URL` in the backend's environment to that service's base URL;
it is not the Atlas API URL. For example, in the backend terminal:

```powershell
$env:ATLAS_API_BASE_URL = "http://127.0.0.1:9000"
uv run uvicorn atlas.api.app:app --reload --host 127.0.0.1 --port 8000
```

Streaming chat requires `OPENAI_API_KEY` (or `ATLAS_LLM_API_KEY`) in the
backend environment. Do not put backend secrets in the web client's
environment or commit them to the repository.

Protected chat also requires `ATLAS_BEARER_TOKEN` on the API. Enter the same
value on the sign-in page; the API compares bearer credentials before starting
an LLM request. Set it in the API terminal before starting Uvicorn:

```powershell
$env:ATLAS_BEARER_TOKEN = "your-team-token"
uv run uvicorn atlas.api.app:app --reload --host 127.0.0.1 --port 8000
```

If ingestion returns `ATLAS_API_BASE_URL is not configured`, configure the
upstream URL and restart the backend. If `/chat/stream` returns
`Chat authentication is not configured`, configure `ATLAS_BEARER_TOKEN`;
`Streaming chat is not configured` means the LLM API key is missing. A Vite
proxy error usually means the API is not running at the configured proxy target.

The ingest action sends `{"endpoints":["/tickets"]}`. The API validates this
request and returns an error if its upstream service is not configured or
unavailable.

Regenerate `src/api/schema.d.ts` from the running backend's OpenAPI document
after API changes. The script expects the backend at `http://localhost:8000`:

```powershell
npm run gen:api
```

`useDocuments` caches `GET /documents` for 30 seconds; successful ingestion
invalidates the list. Query retries use bounded exponential backoff and jitter,
skip 4xx responses, and never retry mutations. Ask Atlas posts to
`/chat/stream`, parses Server-Sent Events incrementally, preserves partial
answers on failure, and supports cancellation, retry, status reporting, and
first-token latency measurement.

## Day 9: streaming answer panel

```mermaid
sequenceDiagram
	participant UI as ChatPanel / useChat
	participant API as FastAPI /chat/stream
	participant LLM as Streaming provider
	UI->>API: POST {message}, AbortSignal
	API-->>UI: status: started
	API->>LLM: Start async token iterator
	loop Each model delta
		LLM-->>API: token text
		API-->>UI: token SSE frame
		UI->>UI: Append to assistant message
	end
	API-->>UI: done: complete
```

The endpoint in `src/atlas/api/routes/chat.py` owns the provider iterator and
encodes each event as a complete SSE frame (`event`, JSON `data`, blank-line
separator). It sends `Cache-Control: no-cache, no-transform` and
`X-Accel-Buffering: no` so intermediaries do not buffer the answer. The browser
uses `fetch` rather than `EventSource` because chat needs a JSON POST and an
`AbortSignal`; `src/api/sse.ts` buffers arbitrary network chunks until it has a
whole frame before parsing it.

`useChat` appends deltas to the current assistant message and measures first
token latency with `performance.now()`, from request start to the first token
callback. The conversation region is present before the request and exposes
`aria-busy` while tokens arrive. A persistent `role="status"` line announces
waiting, streaming, completion, or stop without announcing every token.

| Failure or action | User-visible result | Recovery / server behavior |
| --- | --- | --- |
| 4xx before stream starts | Request validation error | No automatic retry; correct the prompt/request |
| 5xx or network failure before response | Error alert | Bounded retry before consuming the stream; manual Retry remains available |
| Timeout or provider error mid-stream | Error alert and partial answer stays visible | Manual Retry starts a fresh answer; the incomplete text is not silently discarded |
| Connection ends without `done` | Network interruption and partial answer stays visible | Treated as incomplete, not successful; manual Retry |
| Stop or panel unmount | Partial answer stays; status changes to Stopped when user initiated | AbortSignal cancels fetch; closing the response iterator closes the provider stream |

The main implementation boundary is intentionally small: `streamChat` handles
HTTP/SSE transport, `useChat` owns request and message state, and `ChatPanel`
renders controls and accessible status. The tests cover split SSE frames, 4xx
non-retry, missing `done`, mid-stream partial retention, Stop, unmount
cancellation, and the conversation live region. These are the failure cases
that mattered most during integration: TCP chunks are not event boundaries,
HTTP status cannot change after response streaming begins, and an abort must
close the upstream iterator rather than only hide the Stop button.

SSE parsing is tolerant of CRLF separators, comments, unknown fields, and
multiple `data:` lines. Incomplete frames remain buffered while the connection
is open; at EOF, the final buffered frame is parsed before the client checks
whether the required `done` event arrived. A token event with invalid JSON is
treated as a server/protocol error; a clean EOF without `done`, or a
reader/network error after tokens arrived, is treated as an interrupted stream.
In both cases the UI keeps received text and offers manual Retry. Automatic
retries are limited to failures before the response stream is accepted; a 4xx
is never retried, and a response that already emitted tokens is never silently
restarted.

To capture review evidence, run the API and Vite client as described above,
submit a prompt, and capture one image while the status says “Streaming answer”
and a second after completion. For recovery evidence, interrupt the connection
after the first token, restore it, and capture the preserved partial answer with
Retry visible. Include the screenshots with the assignment submission; do not
capture API credentials or private ticket content.

The following captures use a deterministic local SSE response in the browser
to demonstrate UI states; they do not contain a live model answer.

![Atlas Copilot receiving streamed tokens with Stop and first-token status](day9-streaming-in-progress.png)

![Atlas Copilot retaining a partial answer and offering Retry after a connection reset](day9-streaming-retry.png)

![Atlas Copilot showing the completed response after Retry](day9-streaming-complete.png)

Run the TypeScript check, coverage-gated tests, production build, and bundle
budget with `npm run build`; run the coverage-gated component, route,
API-client, and stream-parser tests with `npm test`.

## Day 9: routes, quality gates, and packaging

The client uses nested React Router routes: `/` is the dashboard, `/documents`
lists the collection, `/documents/:docId` opens a document, `/login` accepts a
team bearer token, and `/chat` is protected by that token. The token stays in
memory for the current tab and is attached to JSON API and streamed chat
requests as `Authorization: Bearer …`. The FastAPI chat endpoint validates it
against the server-only `ATLAS_BEARER_TOKEN` setting; it returns an explicit
401 for a missing or incorrect token and a 503 if chat authentication is not
configured. The chat route is lazy-loaded, as are document detail and list
pages.

`npm run build` fails if TypeScript, tests, coverage, or the compressed bundle
budgets fail. Coverage includes application source (excluding generated API
types, tests, and the entry point) and requires 80% lines, functions, and
statements plus 70% branches. The gzip budgets are 120 KiB for the entry
JavaScript, 350 KiB for all JavaScript chunks, and 80 KiB for all CSS. An axe
audit runs against the chat component while a response is streaming and after
completion, including its persistent live status.

For a single-unit deployment, copy `.env.example` to `.env`, provide the same
`ATLAS_BEARER_TOKEN` that the chat user enters, and set an LLM key on the API
only. Then run from the repository root:

```powershell
docker compose up --build
```

Open `http://localhost:8080`. Nginx serves the built SPA, proxies `/api/` to
FastAPI with buffering disabled for SSE, and falls back to `index.html` for
deep links. Only the web port is published; LLM credentials and bearer-token
configuration are passed to the API container and are never baked into the
client bundle. Set `ATLAS_WEB_PORT` in `.env` to change the published port.

## Component library

`src/components/` exports `Button`, `Badge`, `Card`, `MessageBubble`,
`Skeleton`, `Toast`, `Modal`, `EmptyState`, and `Icon`. Components are
presentational; page-level state such as opening the conversation dialog and
submitting the prompt stays in `src/App.tsx`.

The color palette, spacing extensions, font stack, and shadows are defined in
`tailwind.config.js`. Global resets and accessibility defaults live in
`src/styles.css`.
