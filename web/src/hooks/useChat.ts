import { useCallback, useEffect, useRef, useState } from "react";

export type ChatMessage = {
  id: string;
  role: "assistant" | "user";
  content: string;
  timestamp: string;
  status: "sending" | "sent";
};

export type MessageSender = (
  content: string,
  signal: AbortSignal,
) => Promise<string>;

const welcomeMessage: ChatMessage = {
  id: "welcome",
  role: "assistant",
  content:
    "Hi Alex! I can help you find answers, summarize tickets, or spot trends across your support queue.",
  timestamp: "Just now",
  status: "sent",
};

function formatTime(): string {
  return new Intl.DateTimeFormat("en-US", {
    hour: "numeric",
    minute: "2-digit",
  }).format(new Date());
}

export const sendDemoMessage: MessageSender = (content, signal) =>
  new Promise((resolve, reject) => {
    const timeoutId = window.setTimeout(() => {
      signal.removeEventListener("abort", handleAbort);
      resolve(`I received: “${content}” This is a simulated reply from Atlas.`);
    }, 800);

    function handleAbort() {
      window.clearTimeout(timeoutId);
      reject(new DOMException("Message request cancelled.", "AbortError"));
    }

    if (signal.aborted) {
      handleAbort();
      return;
    }

    signal.addEventListener("abort", handleAbort, { once: true });
  });

export function useChat(sender: MessageSender = sendDemoMessage) {
  const [messages, setMessages] = useState<ChatMessage[]>([welcomeMessage]);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const activeRequest = useRef<AbortController | null>(null);
  const nextMessageId = useRef(0);

  useEffect(
    () => () => {
      activeRequest.current?.abort();
      activeRequest.current = null;
    },
    [],
  );

  const sendMessage = useCallback(
    async (content: string): Promise<boolean> => {
      const trimmedContent = content.trim();
      if (!trimmedContent || activeRequest.current) {
        return false;
      }

      const controller = new AbortController();
      const userMessageId = `user-${++nextMessageId.current}`;
      const timestamp = formatTime();
      activeRequest.current = controller;
      setMessages((current) => [
        ...current,
        {
          id: userMessageId,
          role: "user",
          content: trimmedContent,
          timestamp,
          status: "sending",
        },
      ]);
      setIsLoading(true);
      setError(null);

      try {
        const reply = await sender(trimmedContent, controller.signal);
        if (controller.signal.aborted) {
          return false;
        }

        const assistantMessageId = `assistant-${++nextMessageId.current}`;
        setMessages((current) => [
          ...current.map((message) =>
            message.id === userMessageId
              ? { ...message, status: "sent" as const }
              : message,
          ),
          {
            id: assistantMessageId,
            role: "assistant",
            content: reply,
            timestamp: formatTime(),
            status: "sent",
          },
        ]);
        return true;
      } catch (sendError) {
        if (controller.signal.aborted) {
          return false;
        }

        setMessages((current) =>
          current.filter((message) => message.id !== userMessageId),
        );
        setError(
          sendError instanceof Error
            ? sendError.message
            : "The message could not be sent. Please try again.",
        );
        return false;
      } finally {
        if (activeRequest.current === controller) {
          activeRequest.current = null;
        }
        if (!controller.signal.aborted) {
          setIsLoading(false);
        }
      }
    },
    [sender],
  );

  return { messages, isLoading, error, sendMessage };
}
