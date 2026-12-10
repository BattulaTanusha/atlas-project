import { afterEach, describe, expect, it, vi } from "vitest";
import { setAccessToken } from "../auth/token";
import { readSSE, streamChat } from "./sse";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  setAccessToken(null);
});

function streamResponse(text: string): Response {
  const bytes = new TextEncoder().encode(text);
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(bytes.slice(0, 17));
      controller.enqueue(bytes.slice(17));
      controller.close();
    },
  });
  return new Response(body, {
    headers: { "Content-Type": "text/event-stream" },
  });
}

describe("readSSE", () => {
  it("buffers partial frames and yields named events", async () => {
    const response = streamResponse(
      'event: token\r\ndata: {"text":"first"}\r\n\r\nevent: token\r\ndata: {"text":"second"}\r\n\r\n',
    );
    const events = [];
    for await (const event of readSSE(
      response.body as ReadableStream<Uint8Array>,
      new AbortController().signal,
    )) {
      events.push(event);
    }

    expect(events).toEqual([
      { event: "token", data: '{"text":"first"}' },
      { event: "token", data: '{"text":"second"}' },
    ]);
  });
});

describe("streamChat", () => {
  it("renders tokens from an SSE response and requires a done event", async () => {
    setAccessToken("stream-token");
    const fetch = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      expect(new Headers(init?.headers).get("Authorization")).toBe(
        "Bearer stream-token",
      );
      return streamResponse(
        'event: status\ndata: {"status":"started"}\n\n' +
          'event: token\ndata: {"text":"Hello "}\n\n' +
          'event: token\ndata: {"text":"Atlas"}\n\n' +
          'event: done\ndata: {"status":"complete"}\n\n',
      );
    });
    vi.stubGlobal(
      "fetch",
      fetch,
    );
    const tokens: string[] = [];

    await streamChat(
      { message: "Say hello to the support team" },
      new AbortController().signal,
      (token) => tokens.push(token),
    );

    expect(tokens).toEqual(["Hello ", "Atlas"]);
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("does not retry 4xx responses", async () => {
    const fetch = vi.fn(async () =>
      new Response(JSON.stringify({ detail: "Invalid message." }), {
        status: 422,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetch);

    await expect(
      streamChat(
        { message: "Invalid input" },
        new AbortController().signal,
        () => undefined,
      ),
    ).rejects.toMatchObject({
      kind: "client",
      status: 422,
      message: "Invalid message.",
    });
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("reports a dropped stream that never sends done", async () => {
    const fetch = vi.fn(async () =>
      streamResponse('event: token\ndata: {"text":"Partial answer"}\n\n'),
    );
    vi.stubGlobal("fetch", fetch);
    const tokens: string[] = [];

    await expect(
      streamChat(
        { message: "Explain the VPN issue" },
        new AbortController().signal,
        (token) => tokens.push(token),
      ),
    ).rejects.toMatchObject({
      kind: "network",
      message: "The connection closed before the answer completed.",
    });

    expect(tokens).toEqual(["Partial answer"]);
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("rejects malformed JSON in a token frame without retrying", async () => {
    const fetch = vi.fn(async () =>
      streamResponse(
        "event: token\ndata: {not-json}\n\nevent: done\ndata: {}\n\n",
      ),
    );
    vi.stubGlobal("fetch", fetch);

    await expect(
      streamChat(
        { message: "Explain the VPN issue" },
        new AbortController().signal,
        () => undefined,
      ),
    ).rejects.toMatchObject({
      kind: "server",
      message: "The answer stream contained invalid data.",
    });
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("keeps tokens received before a network interruption", async () => {
    const fetch = vi.fn(async () => {
      let tokenSent = false;
      const body = new ReadableStream<Uint8Array>({
        pull(controller) {
          if (!tokenSent) {
            tokenSent = true;
            controller.enqueue(
              new TextEncoder().encode(
                'event: token\ndata: {"text":"Partial answer"}\n\n',
              ),
            );
          } else {
            controller.error(new TypeError("Connection reset."));
          }
        },
      });
      return new Response(body, {
        headers: { "Content-Type": "text/event-stream" },
      });
    });
    vi.stubGlobal("fetch", fetch);
    const tokens: string[] = [];

    await expect(
      streamChat(
        { message: "Explain the VPN issue" },
        new AbortController().signal,
        (token) => tokens.push(token),
      ),
    ).rejects.toMatchObject({ kind: "network" });

    expect(tokens).toEqual(["Partial answer"]);
    expect(fetch).toHaveBeenCalledOnce();
  });
});
