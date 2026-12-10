import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import axe from "axe-core";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../api/client";
import type { MessageSender } from "../hooks/useChat";
import { ChatPanel } from "./ChatPanel";

afterEach(cleanup);

describe("ChatPanel", () => {
  it("shows a message optimistically while sending, then renders the reply", async () => {
    let resolveReply: () => void = () => undefined;
    let emitToken: (token: string) => void = () => undefined;
    const sender = vi.fn(
      (
        _content: string,
        _signal: AbortSignal,
        onToken: (token: string) => void,
      ) =>
        new Promise<void>((resolve) => {
          emitToken = onToken;
          resolveReply = resolve;
        }),
    );
    render(<ChatPanel sender={sender} />);

    expect(screen.getByRole("region", { name: "Conversation" })).toHaveAttribute(
      "aria-busy",
      "false",
    );
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
    const input = screen.getByRole("textbox", { name: "Ask Atlas a question" });
    fireEvent.change(input, { target: { value: "Summarize recent tickets" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));

    expect(screen.getByText("Summarize recent tickets")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Waiting for the first token",
    );
    expect(screen.getByRole("button", { name: "Send message" })).toBeDisabled();
    expect(sender).toHaveBeenCalledWith(
      "Summarize recent tickets",
      expect.any(AbortSignal),
      expect.any(Function),
    );

    await act(async () => {
      emitToken("There are three ");
    });
    expect(screen.getByText("There are three")).toBeInTheDocument();

    await act(async () => {
      emitToken("recent critical tickets.");
      resolveReply();
    });

    expect(
      await screen.findByText("There are three recent critical tickets."),
    ).toBeInTheDocument();
    expect(input).toHaveValue("");
    expect(screen.getByRole("status")).toHaveTextContent(
      "Answer complete · first token in",
    );
  });

  it("follows streamed messages until the reader scrolls up", async () => {
    let emitToken: (token: string) => void = () => undefined;
    const sender = vi.fn(
      (
        _content: string,
        _signal: AbortSignal,
        onToken: (token: string) => void,
      ) =>
        new Promise<void>(() => {
          emitToken = onToken;
        }),
    );
    render(<ChatPanel sender={sender} />);

    const conversation = screen.getByRole("region", { name: "Conversation" });
    Object.defineProperties(conversation, {
      clientHeight: { configurable: true, value: 300 },
      scrollHeight: { configurable: true, value: 600 },
      scrollTop: { configurable: true, writable: true, value: 0 },
    });
    fireEvent.change(screen.getByRole("textbox", { name: "Ask Atlas a question" }), {
      target: { value: "Check the latest VPN issue" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));

    await waitFor(() => expect(conversation.scrollTop).toBe(600));

    conversation.scrollTop = 0;
    fireEvent.scroll(conversation);
    await act(async () => emitToken("New streamed detail."));

    expect(await screen.findByText("New streamed detail.")).toBeInTheDocument();
    expect(conversation.scrollTop).toBe(0);
  });

  it("keeps a partial answer after stream failure and retries it", async () => {
    let attempt = 0;
    const sender: MessageSender = vi.fn(async (content, _signal, onToken) => {
      attempt += 1;
      if (attempt === 1) {
        onToken("Some partial text.");
        throw new Error("Stream disconnected.");
      }
      onToken(`Atlas reply to: ${content}`);
    });
    render(<ChatPanel sender={sender} />);

    const input = screen.getByRole("textbox", { name: "Ask Atlas a question" });
    fireEvent.change(input, { target: { value: "Check ticket status" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));

    expect(
      await screen.findByRole("alert"),
    ).toHaveTextContent("Stream disconnected.");
    expect(screen.getByText("Some partial text.")).toBeInTheDocument();
    expect(input).toHaveValue("Check ticket status");

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(
      await screen.findByText("Atlas reply to: Check ticket status"),
    ).toBeInTheDocument();
    expect(input).toHaveValue("");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("validates the draft before sending", () => {
    const sender = vi.fn<MessageSender>();
    render(<ChatPanel sender={sender} />);

    const input = screen.getByRole("textbox", { name: "Ask Atlas a question" });
    fireEvent.change(input, { target: { value: "hi" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));

    expect(screen.getByRole("alert")).toHaveTextContent(
      "Your message must be at least 3 characters.",
    );
    expect(sender).not.toHaveBeenCalled();
    expect(screen.queryByText("hi")).not.toBeInTheDocument();
  });

  it("keeps the streamed answer and status accessible as tokens arrive", async () => {
    let emitToken: (token: string) => void = () => undefined;
    let finish: () => void = () => undefined;
    const sender = vi.fn(
      (
        _content: string,
        _signal: AbortSignal,
        onToken: (token: string) => void,
      ) =>
        new Promise<void>((resolve) => {
          emitToken = onToken;
          finish = resolve;
        }),
    );
    const { container } = render(<ChatPanel sender={sender} />);
    const status = screen.getByRole("status");

    expect(status).toBeEmptyDOMElement();
    fireEvent.change(
      screen.getByRole("textbox", { name: "Ask Atlas a question" }),
      { target: { value: "Explain the latest ticket" } },
    );
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    expect(await screen.findByText("Waiting for the first token…")).toBeInTheDocument();

    await act(async () => emitToken("A streamed answer."));

    expect(
      screen.getByRole("region", { name: "Conversation" }),
    ).toHaveAttribute("aria-busy", "true");
    const streamingAudit = await axe.run(container, {
      rules: { "color-contrast": { enabled: false } },
    });
    expect(streamingAudit.violations).toEqual([]);

    await act(async () => finish());
    expect(status).toHaveTextContent("Answer complete");
    expect(
      screen.getByRole("region", { name: "Conversation" }),
    ).toHaveAttribute("aria-busy", "false");
    const completedAudit = await axe.run(container, {
      rules: { "color-contrast": { enabled: false } },
    });
    expect(completedAudit.violations).toEqual([]);
  });

  it("aborts an in-flight send when the panel unmounts", async () => {
    const sender = vi.fn(
      (
        _content: string,
        _signal: AbortSignal,
        _onToken: (token: string) => void,
      ) => new Promise<void>(() => {}),
    );
    const { unmount } = render(<ChatPanel sender={sender} />);
    fireEvent.change(
      screen.getByRole("textbox", { name: "Ask Atlas a question" }),
      { target: { value: "Check ticket status" } },
    );
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await waitFor(() => expect(sender).toHaveBeenCalledOnce());
    const signal = sender.mock.calls[0][1];

    unmount();

    expect(signal.aborted).toBe(true);
  });

  it("stops a stream, keeps received text, and offers retry", async () => {
    let emitToken: (token: string) => void = () => undefined;
    let requestSignal: AbortSignal | undefined;
    const sender = vi.fn(
      (
        _content: string,
        signal: AbortSignal,
        onToken: (token: string) => void,
      ) =>
        new Promise<void>(() => {
          requestSignal = signal;
          emitToken = onToken;
        }),
    );
    render(<ChatPanel sender={sender} />);
    fireEvent.change(
      screen.getByRole("textbox", { name: "Ask Atlas a question" }),
      { target: { value: "Summarize this ticket" } },
    );
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await act(async () => emitToken("Partial answer"));

    fireEvent.click(screen.getByRole("button", { name: "Stop" }));

    expect(requestSignal?.aborted).toBe(true);
    expect(screen.getByText("Partial answer")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Stopped · partial answer kept",
    );
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("stops the current stream when Escape is pressed", async () => {
    let requestSignal: AbortSignal | undefined;
    const sender = vi.fn(
      (
        _content: string,
        signal: AbortSignal,
        _onToken: (token: string) => void,
      ) =>
        new Promise<void>(() => {
          requestSignal = signal;
        }),
    );
    render(<ChatPanel sender={sender} />);
    fireEvent.change(
      screen.getByRole("textbox", { name: "Ask Atlas a question" }),
      { target: { value: "Stop this response" } },
    );
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await waitFor(() => expect(sender).toHaveBeenCalledOnce());

    fireEvent.keyDown(document, { key: "Escape" });

    expect(requestSignal?.aborted).toBe(true);
    expect(screen.getByRole("status")).toHaveTextContent(
      "Stopped · partial answer kept",
    );
  });

  it("does not offer retry for a client error", async () => {
    const sender: MessageSender = vi.fn(async () => {
      throw new ApiError("client", "The request is invalid.", 422);
    });
    render(<ChatPanel sender={sender} />);
    fireEvent.change(
      screen.getByRole("textbox", { name: "Ask Atlas a question" }),
      { target: { value: "Try a valid prompt" } },
    );
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Request rejected (422)",
    );
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  });
});
