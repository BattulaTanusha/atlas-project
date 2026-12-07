import type { HTMLAttributes } from "react";

export type MessageRole = "assistant" | "user";

export interface MessageBubbleProps extends HTMLAttributes<HTMLDivElement> {
  role: MessageRole;
  content: string;
  timestamp: string;
}

export function MessageBubble({
  role,
  content,
  timestamp,
  className = "",
  ...props
}: MessageBubbleProps) {
  const isAssistant = role === "assistant";

  return (
    <div
      className={`flex gap-3 ${isAssistant ? "" : "flex-row-reverse"} ${className}`}
      {...props}
    >
      <div
        aria-hidden="true"
        className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-xs font-bold ${isAssistant ? "bg-atlas-primary-soft text-atlas-primary" : "bg-atlas-ink text-white"}`}
      >
        {isAssistant ? "A" : "Y"}
      </div>
      <div className={`max-w-[85%] ${isAssistant ? "" : "text-right"}`}>
        <div className="mb-1.5 flex items-center gap-2 text-[11px]">
          <span className="font-bold text-atlas-ink">
            {isAssistant ? "Atlas Copilot" : "You"}
          </span>
          <time className="text-atlas-muted">{timestamp}</time>
        </div>
        <p
          className={`rounded-2xl px-4 py-3 text-sm leading-6 ${isAssistant ? "rounded-tl-md bg-atlas-canvas text-atlas-ink" : "rounded-tr-md bg-atlas-primary text-white"}`}
        >
          {content}
        </p>
      </div>
    </div>
  );
}
