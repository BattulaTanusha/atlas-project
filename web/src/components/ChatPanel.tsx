import { useState, type FormEvent } from "react";
import { useChat, type MessageSender } from "../hooks/useChat";
import { Button } from "./Button";
import { Icon } from "./Icon";
import { MessageBubble } from "./MessageBubble";

const suggestions = [
  "Summarize the latest critical tickets",
  "Find articles about account access",
  "What changed in the support queue today?",
];

function validateMessage(message: string): string {
  const length = message.trim().length;
  if (length === 0) {
    return "Enter a message before sending.";
  }
  if (length < 3) {
    return "Your message must be at least 3 characters.";
  }
  if (length > 500) {
    return "Your message must be 500 characters or fewer.";
  }
  return "";
}

export interface ChatPanelProps {
  sender?: MessageSender;
}

export function ChatPanel({ sender }: ChatPanelProps) {
  const { messages, isLoading, error, sendMessage } = useChat(sender);
  const [draft, setDraft] = useState("");
  const [touched, setTouched] = useState(false);
  const validationError = validateMessage(draft);
  const visibleValidationError = touched ? validationError : "";

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setTouched(true);
    if (isLoading || validationError) {
      return;
    }

    if (await sendMessage(draft)) {
      setDraft("");
      setTouched(false);
    }
  }

  function chooseSuggestion(suggestion: string) {
    setDraft(suggestion);
    setTouched(false);
    document.getElementById("copilot-prompt")?.focus();
  }

  return (
    <div className="space-y-5">
      <div
        aria-live="polite"
        aria-relevant="additions text"
        className="max-h-96 space-y-5 overflow-y-auto"
      >
        {messages.map((message) => (
          <MessageBubble
            content={message.content}
            key={message.id}
            role={message.role}
            timestamp={
              message.status === "sending" ? "Sending..." : message.timestamp
            }
          />
        ))}
      </div>

      {isLoading && (
        <p className="text-xs text-atlas-muted" role="status">
          Atlas is thinking…
        </p>
      )}
      {error && (
        <p className="rounded-lg bg-atlas-rose px-3 py-2 text-xs text-atlas-red" role="alert">
          Could not send your message. Your draft is still here. {error}
        </p>
      )}

      <div>
        <p className="mb-2.5 text-[11px] font-semibold text-atlas-muted">
          TRY ASKING
        </p>
        <div className="flex flex-wrap gap-2">
          {suggestions.map((suggestion) => (
            <button
              className="rounded-full border border-atlas-line px-3 py-2 text-left text-[11px] font-medium text-atlas-muted transition hover:border-atlas-primary/30 hover:bg-atlas-primary-soft hover:text-atlas-primary disabled:opacity-50"
              disabled={isLoading}
              key={suggestion}
              onClick={() => chooseSuggestion(suggestion)}
              type="button"
            >
              {suggestion}
            </button>
          ))}
        </div>
      </div>

      <form
        className="flex items-center gap-2 rounded-xl border border-atlas-line bg-white p-2 pl-4 transition focus-within:border-atlas-primary/50 focus-within:ring-2 focus-within:ring-atlas-primary/10"
        noValidate
        onSubmit={handleSubmit}
      >
        <label className="sr-only" htmlFor="copilot-prompt">
          Ask Atlas a question
        </label>
        <input
          aria-describedby={
            visibleValidationError ? "copilot-prompt-error" : undefined
          }
          aria-invalid={Boolean(visibleValidationError)}
          className="min-w-0 flex-1 bg-transparent py-2 text-sm text-atlas-ink outline-none placeholder:text-atlas-muted/70"
          disabled={isLoading}
          id="copilot-prompt"
          maxLength={500}
          onBlur={() => setTouched(true)}
          onChange={(event) => setDraft(event.target.value)}
          placeholder="Ask anything about your support team..."
          value={draft}
        />
        <Button
          aria-label="Send message"
          className="h-9 min-h-9 w-9 rounded-lg !p-0"
          disabled={isLoading || !draft.trim()}
          size="sm"
          type="submit"
        >
          <Icon name="arrow-up" size={16} />
        </Button>
      </form>
      {visibleValidationError && (
        <p className="-mt-3 text-xs text-atlas-red" id="copilot-prompt-error" role="alert">
          {visibleValidationError}
        </p>
      )}
      <p className="text-center text-[10px] text-atlas-muted">
        Atlas can make mistakes. Check important information.
      </p>
    </div>
  );
}
