import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MessageSender } from "../hooks/useChat";
import { ChatPanel } from "./ChatPanel";

afterEach(cleanup);

describe("ChatPanel", () => {
  it("shows a message optimistically while sending, then renders the reply", async () => {
    let resolveReply: (reply: string) => void = () => undefined;
    const sender = vi.fn(
      (_content: string, _signal: AbortSignal) =>
        new Promise<string>((resolve) => {
          resolveReply = resolve;
        }),
    );
    render(<ChatPanel sender={sender} />);

    const input = screen.getByRole("textbox", { name: "Ask Atlas a question" });
    fireEvent.change(input, { target: { value: "Summarize recent tickets" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));

    expect(screen.getByText("Summarize recent tickets")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Atlas is thinking");
    expect(screen.getByRole("button", { name: "Send message" })).toBeDisabled();
    expect(sender).toHaveBeenCalledWith(
      "Summarize recent tickets",
      expect.any(AbortSignal),
    );

    await act(async () => {
      resolveReply("There are three recent critical tickets.");
    });

    expect(
      await screen.findByText("There are three recent critical tickets."),
    ).toBeInTheDocument();
    expect(input).toHaveValue("");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("rolls back a failed optimistic message, keeps the draft, and can retry", async () => {
    let attempt = 0;
    const sender: MessageSender = vi.fn(async (content) => {
      attempt += 1;
      if (attempt === 1) {
        throw new Error("Network unavailable.");
      }
      return `Atlas reply to: ${content}`;
    });
    render(<ChatPanel sender={sender} />);

    const input = screen.getByRole("textbox", { name: "Ask Atlas a question" });
    fireEvent.change(input, { target: { value: "Check ticket status" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));

    expect(
      await screen.findByRole("alert"),
    ).toHaveTextContent("Network unavailable.");
    expect(screen.queryByText("Check ticket status")).not.toBeInTheDocument();
    expect(input).toHaveValue("Check ticket status");
    expect(screen.getByRole("button", { name: "Send message" })).toBeEnabled();

    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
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

  it("aborts an in-flight send when the panel unmounts", async () => {
    const sender = vi.fn(
      (_content: string, _signal: AbortSignal) => new Promise<string>(() => {}),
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
});
