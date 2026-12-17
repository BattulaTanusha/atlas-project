import type { paths } from "./schema";
import { API_BASE_URL, ApiError, type ApiErrorKind } from "./client";
import { getAccessToken } from "../auth/token";

export type ChatStreamRequest =
  paths["/chat/stream"]["post"]["requestBody"]["content"]["application/json"];
export type ChatSource = { n: number; doc_id: string; title: string; quote: string };

type StreamEvent = {
  event: string;
  data: string;
};

function parseFrame(frame: string): StreamEvent | null {
  let event = "message";
  const data: string[] = [];

  for (const line of frame.split(/\r?\n/)) {
    if (!line || line.startsWith(":")) {
      continue;
    }
    const separator = line.indexOf(":");
    const field = separator < 0 ? line : line.slice(0, separator);
    const value = separator < 0 ? "" : line.slice(separator + 1).replace(/^ /, "");
    if (field === "event") {
      event = value;
    } else if (field === "data") {
      data.push(value);
    }
  }

  return data.length ? { event, data: data.join("\n") } : null;
}

export async function* readSSE(
  body: ReadableStream<Uint8Array>,
  signal: AbortSignal,
): AsyncGenerator<StreamEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let completed = false;

  try {
    while (true) {
      if (signal.aborted) {
        throw signal.reason;
      }
      const { done, value } = await reader.read();
      if (done) {
        completed = true;
        buffer += decoder.decode();
        break;
      }

      buffer += decoder.decode(value, { stream: true });
      while (true) {
        const boundary = /\r?\n\r?\n/.exec(buffer);
        if (!boundary || boundary.index === undefined) {
          break;
        }
        const frame = buffer.slice(0, boundary.index);
        buffer = buffer.slice(boundary.index + boundary[0].length);
        const parsed = parseFrame(frame);
        if (parsed) {
          yield parsed;
        }
      }
    }

    const trailing = parseFrame(buffer);
    if (trailing) {
      yield trailing;
    }
  } finally {
    if (!completed) {
      await reader.cancel();
    }
    reader.releaseLock();
  }
}

function abortError(
  callerSignal: AbortSignal,
  timeoutSignal: AbortSignal,
): ApiError | null {
  if (callerSignal.aborted) {
    return new ApiError("aborted", "The request was cancelled.");
  }
  if (timeoutSignal.aborted) {
    return new ApiError("timeout", "The request timed out.");
  }
  return null;
}

function delay(milliseconds: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const timeoutId = window.setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, milliseconds);

    function onAbort() {
      window.clearTimeout(timeoutId);
      reject(signal.reason);
    }

    if (signal.aborted) {
      onAbort();
    } else {
      signal.addEventListener("abort", onAbort, { once: true });
    }
  });
}

async function responseError(response: Response): Promise<ApiError> {
  let detail: unknown;
  try {
    detail = await response.json();
  } catch {
    detail = undefined;
  }
  const message =
    typeof detail === "object" &&
    detail !== null &&
    "detail" in detail &&
    typeof detail.detail === "string"
      ? detail.detail
      : `Request failed with status ${response.status}.`;
  const kind: ApiErrorKind = response.status < 500 ? "client" : "server";
  return new ApiError(kind, message, response.status, detail);
}

export async function createChatSession(signal: AbortSignal): Promise<string> {
  let response: Response;
  try {
    const token = getAccessToken();
    response = await fetch(`${API_BASE_URL.replace(/\/$/, "")}/chat/session`, {
      method: "POST",
      headers: token ? { Authorization: "Bearer " + token } : {},
      signal,
    });
  } catch (error) {
    if (signal.aborted) {
      throw new ApiError("aborted", "The request was cancelled.");
    }
    throw new ApiError(
      "network",
      error instanceof Error ? error.message : "The network request failed.",
    );
  }
  if (!response.ok) {
    throw await responseError(response);
  }
  let payload: unknown;
  try {
    payload = await response.json();
  } catch {
    throw new ApiError("server", "The server returned an invalid session.");
  }
  if (
    typeof payload !== "object" ||
    payload === null ||
    !("session_id" in payload) ||
    typeof payload.session_id !== "string"
  ) {
    throw new ApiError("server", "The server returned an invalid session.");
  }
  return payload.session_id;
}

export async function streamChat(
  request: ChatStreamRequest,
  signal: AbortSignal,
  onToken: (token: string) => void,
  onSources: (sources: ChatSource[]) => void = () => undefined,
): Promise<ChatSource[]> {
  const timeoutController = new AbortController();
  const timeoutId = window.setTimeout(
    () => timeoutController.abort(new DOMException("Request timed out.", "TimeoutError")),
    60_000,
  );
  const combinedSignal = AbortSignal.any([signal, timeoutController.signal]);
  let response: Response | undefined;
  let done = false;
  let citations: ChatSource[] = [];

  try {
    for (let attempt = 0; attempt < 3; attempt += 1) {
      try {
        const headers = new Headers({
          "Content-Type": "application/json",
          Accept: "text/event-stream",
        });
        const token = getAccessToken();
        if (token) {
          headers.set("Authorization", "Bearer " + token);
        }
        response = await fetch(
          `${API_BASE_URL.replace(/\/$/, "")}/chat/stream`,
          {
            method: "POST",
            headers,
            body: JSON.stringify(request),
            signal: combinedSignal,
          },
        );
      } catch (error) {
        const aborted = abortError(signal, timeoutController.signal);
        if (aborted) {
          throw aborted;
        }
        if (attempt === 2) {
          throw new ApiError(
            "network",
            error instanceof Error ? error.message : "The network request failed.",
          );
        }
        await delay(
          Math.min(1000 * 2 ** attempt, 10_000) * (0.5 + Math.random()),
          combinedSignal,
        );
        continue;
      }

      if (response.ok) {
        break;
      }

      const error = await responseError(response);
      if (error.kind !== "server" || attempt === 2) {
        throw error;
      }
      await response.body?.cancel();
      await delay(
        Math.min(1000 * 2 ** attempt, 10_000) * (0.5 + Math.random()),
        combinedSignal,
      );
    }

    if (!response?.ok || !response.body) {
      throw new ApiError("network", "The server returned no answer stream.");
    }

    const contentType = response.headers.get("content-type") ?? "";
    if (!contentType.includes("text/event-stream")) {
      throw new ApiError("server", "The server did not return an event stream.");
    }

    for await (const event of readSSE(response.body, combinedSignal)) {
      if (event.event === "token") {
        let payload: unknown;
        try {
          payload = JSON.parse(event.data);
        } catch {
          throw new ApiError("server", "The answer stream contained invalid data.");
        }
        if (
          typeof payload === "object" &&
          payload !== null &&
          "text" in payload &&
          typeof payload.text === "string"
        ) {
          onToken(payload.text);
        }
      } else if (event.event === "sources") {
        let payload: unknown;
        try {
          payload = JSON.parse(event.data);
        } catch {
          throw new ApiError("server", "The source event contained invalid data.");
        }
        if (
          typeof payload !== "object" ||
          payload === null ||
          !("sources" in payload) ||
          !Array.isArray(payload.sources) ||
          !payload.sources.every(isChatSource)
        ) {
          throw new ApiError("server", "The source event contained invalid data.");
        }
        onSources(payload.sources);
      } else if (event.event === "error") {
        let payload: unknown;
        try {
          payload = JSON.parse(event.data);
        } catch {
          throw new ApiError("server", "The answer stream failed.");
        }
        if (
          typeof payload !== "object" ||
          payload === null ||
          !("message" in payload) ||
          typeof payload.message !== "string"
        ) {
          throw new ApiError("server", "The answer stream failed.");
        }
        const kind =
          "kind" in payload && payload.kind === "timeout" ? "timeout" : "server";
        throw new ApiError(kind, payload.message);
      } else if (event.event === "done") {
        done = true;
        let payload: unknown;
        try {
          payload = JSON.parse(event.data);
        } catch {
          throw new ApiError("server", "The completion event contained invalid data.");
        }
        if (
          typeof payload === "object" &&
          payload !== null &&
          "citations" in payload &&
          Array.isArray(payload.citations) &&
          payload.citations.every(isChatSource)
        ) {
          citations = payload.citations;
        }
      }
    }

    const aborted = abortError(signal, timeoutController.signal);
    if (aborted) {
      throw aborted;
    }
    if (!done) {
      throw new ApiError("network", "The connection closed before the answer completed.");
    }
    return citations;
  } catch (error) {
    const aborted = abortError(signal, timeoutController.signal);
    if (aborted) {
      throw aborted;
    }
    if (error instanceof ApiError) {
      throw error;
    }
    throw new ApiError(
      "network",
      error instanceof Error ? error.message : "The answer stream disconnected.",
    );
  } finally {
    window.clearTimeout(timeoutId);
  }
}

function isChatSource(value: unknown): value is ChatSource {
  return (
    typeof value === "object" &&
    value !== null &&
    "n" in value &&
    typeof value.n === "number" &&
    "doc_id" in value &&
    typeof value.doc_id === "string" &&
    "title" in value &&
    typeof value.title === "string" &&
    "quote" in value &&
    typeof value.quote === "string"
  );
}
