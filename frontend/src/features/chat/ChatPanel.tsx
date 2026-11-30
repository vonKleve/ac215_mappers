import { useState, useRef, useEffect, useMemo } from "react";
import Markdown from "react-markdown";
import { useNavigate } from "react-router-dom";
import { useSessionData } from "@/session/SessionData";
import { ask } from "@/api/chat";
import { apiErrorMessage } from "@/api/client";
import { Banner } from "@/components/Banner";
import { Spinner } from "@/components/Spinner";
import type { ChatMessage } from "@/api/types";
import styles from "./ChatPanel.module.css";

/**
 * Convert inline citations like [Observation/123] into Markdown links
 * pointing to /app/records?type=Observation.
 *
 * The link target is intercepted by the custom <a> renderer below.
 */
function linkCitations(text: string): string {
  return text.replace(
    /\[(\w+)\/([^\]]+)\]/g,
    (_match, resourceType: string, id: string) =>
      `[${resourceType}/${id}](/app/records?type=${encodeURIComponent(resourceType)})`
  );
}

export function ChatPanel() {
  const { messages, setMessages } = useSessionData();
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const navigate = useNavigate();
  const endRef = useRef<HTMLDivElement>(null);

  // Scroll to bottom on new messages
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  const handleSend = async () => {
    const trimmed = input.trim();
    if (!trimmed || sending) return;

    const userMsg: ChatMessage = { role: "user", content: trimmed };
    const updated = [...messages, userMsg];
    setMessages(updated);
    setInput("");
    setError(null);
    setSending(true);

    try {
      const { response } = await ask({ messages: updated });
      setMessages([...updated, { role: "assistant", content: response }]);
    } catch (err) {
      setError(apiErrorMessage(err));
    } finally {
      setSending(false);
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  const handleCitationClick = (resourceType: string) => {
    navigate(`/app/records?type=${encodeURIComponent(resourceType)}`);
  };

  return (
    <div className={styles.panel}>
      <div className={styles.messages}>
        {messages.length === 0 && (
          <p className={styles.placeholder}>
            Ask about this patient's records...
          </p>
        )}
        {messages.map((msg, i) => (
          <div key={i} className={msg.role === "user" ? styles.userBubble : styles.assistantBubble}>
            <CitationMarkdown
              content={msg.content}
              onCitationClick={handleCitationClick}
              isUser={msg.role === "user"}
            />
          </div>
        ))}
        {sending && (
          <div className={styles.assistantBubble}>
            <Spinner label="Searching the record..." />
          </div>
        )}
        {error && (
          <Banner variant="error" message={error} onDismiss={() => setError(null)} />
        )}
        <div ref={endRef} />
      </div>

      <div className={styles.inputBar}>
        <textarea
          className={styles.textarea}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder="Ask about this patient's records..."
          rows={2}
          disabled={sending}
        />
        <button
          className={styles.sendButton}
          onClick={handleSend}
          disabled={sending || !input.trim()}
        >
          Send
        </button>
      </div>
    </div>
  );
}

/**
 * Renders content as Markdown, converting [Resource/id] patterns into
 * clickable links that navigate to the Records tab.
 */
function CitationMarkdown({
  content,
  onCitationClick,
  isUser,
}: {
  content: string;
  onCitationClick: (resourceType: string) => void;
  isUser: boolean;
}) {
  const processed = useMemo(() => linkCitations(content), [content]);

  return (
    <Markdown
      components={{
        a: ({ href, children }) => {
          if (!href) return <span>{children}</span>;
          // Intercept /app/records?type=... links
          const match = href.match(/^\/app\/records\?type=(\w+)$/);
          if (match) {
            return (
              <a
                href={href}
                className={`${styles.citation} ${isUser ? styles.citationUser : ""}`}
                onClick={(e) => {
                  e.preventDefault();
                  onCitationClick(match[1]!);
                }}
              >
                {children}
              </a>
            );
          }
          // Normal links
          return (
            <a href={href} target="_blank" rel="noopener noreferrer">
              {children}
            </a>
          );
        },
      }}
    >
      {processed}
    </Markdown>
  );
}
