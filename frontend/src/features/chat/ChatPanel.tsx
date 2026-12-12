import { useState, useRef, useEffect, useMemo } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { useNavigate } from "react-router";
import { useSessionData } from "@/session/SessionData";
import { ask } from "@/api/endpoints";
import { apiErrorMessage } from "@/api/client";
import { Banner } from "@/components/Banner";
import { Spinner } from "@/components/Spinner";
import { recordLink } from "@/features/records/recordLink";
import type { ChatMessage } from "@/api/endpoints";
import styles from "./ChatPanel.module.css";

// One citation, such as Observation/123; a bracket may hold several, separated by commas or semicolons
const CITATION = String.raw`[A-Za-z]+\/[^\],;\s]+`;
const CITATION_GROUP = new RegExp(String.raw`\[(${CITATION}(?:\s*[,;]\s*${CITATION})*)\]`, "g");

// GitHub-flavoured Markdown: the model often answers a trend question with a table
const REMARK_PLUGINS = [remarkGfm];

/**
 * Convert inline citations like [Observation/123] into Markdown links to that record in the Records
 * tab; [Observation/1, Observation/2] becomes two links.
 *
 * The link target is intercepted by the custom <a> renderer below.
 */
function linkCitations(text: string): string {
  return text.replace(CITATION_GROUP, (_match, group: string) =>
    group
      .split(/\s*[,;]\s*/)
      .map((id) => `[${id}](${recordLink(id)})`)
      .join(", "),
  );
}

// An answer is revealed at about 2 characters per frame (60 fps), but never takes longer than this,
// so a long answer does not keep the user waiting
const MS_PER_CHAR = 8;
const MAX_TYPING_MS = 2000;

const prefersReducedMotion = () =>
  typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** How many characters of `text` to show: all of them unless `animate`, else growing frame by frame. */
function useTypedLength(text: string, animate: boolean, onProgress: () => void): number {
  const [shown, setShown] = useState(animate ? 0 : text.length);
  // Latest callback without restarting the animation when the parent re-renders
  const progress = useRef(onProgress);
  useEffect(() => { progress.current = onProgress; });

  useEffect(() => {
    if (!animate || text.length === 0) return;
    const duration = Math.min(text.length * MS_PER_CHAR, MAX_TYPING_MS);
    const start = performance.now();
    let frame = 0;
    const tick = () => {
      const fraction = Math.min(1, (performance.now() - start) / duration);
      setShown(Math.ceil(text.length * fraction));
      progress.current();
      if (fraction < 1) frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [text, animate]);

  return animate ? shown : text.length;
}

function TypedMarkdown({
  content,
  animate,
  onProgress,
  onCitationClick,
}: {
  content: string;
  animate: boolean;
  onProgress: () => void;
  onCitationClick: (href: string) => void;
}) {
  const shown = useTypedLength(content, animate, onProgress);
  return <CitationMarkdown content={content.slice(0, shown)} onCitationClick={onCitationClick} />;
}

export function ChatPanel() {
  const { messages, setMessages } = useSessionData();
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const navigate = useNavigate();
  const endRef = useRef<HTMLDivElement>(null);
  // The answer being typed out. Only a fresh answer is; this panel remounts when the user returns
  // from the Records tab, and the earlier answers then show in full at once.
  const [typingIndex, setTypingIndex] = useState<number | null>(null);

  // Scroll to bottom on new messages
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  // ... and while an answer grows (instant: a smooth scroll restarted every frame lags behind)
  const scrollToEnd = () => endRef.current?.scrollIntoView({ behavior: "auto" });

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
      const response = await ask(updated);
      setMessages([...updated, { role: "assistant", content: response }]);
      setTypingIndex(prefersReducedMotion() ? null : updated.length);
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

  const handleCitationClick = (href: string) => navigate(href);

  return (
    <div className={styles.panel}>
      <div className={styles.messages}>
        {messages.length === 0 && (
          <p className="placeholder">
            Ask about this patient's records...
          </p>
        )}
        {messages.map((msg, i) => (
          <div key={i} className={msg.role === "user" ? styles.userBubble : styles.assistantBubble}>
            {msg.role === "user" ? (
              <p>{msg.content}</p>
            ) : (
              <TypedMarkdown
                content={msg.content}
                animate={i === typingIndex}
                onProgress={scrollToEnd}
                onCitationClick={handleCitationClick}
              />
            )}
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
          className={`input ${styles.textarea}`}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder="Ask about this patient's records..."
          rows={2}
          disabled={sending}
        />
        <button
          className="button"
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
 * clickable links that open that record in the Records tab.
 */
function CitationMarkdown({
  content,
  onCitationClick,
}: {
  content: string;
  onCitationClick: (href: string) => void;
}) {
  const processed = useMemo(() => linkCitations(content), [content]);

  return (
    <Markdown
      remarkPlugins={REMARK_PLUGINS}
      components={{
        // A wide table scrolls inside the bubble instead of widening it
        table: ({ children }) => (
          <div className={styles.tableScroll}>
            <table>{children}</table>
          </div>
        ),
        a: ({ href, children }) => {
          if (!href) return <span>{children}</span>;
          // Intercept citation links (/app/records?type=...&record=...)
          if (href.startsWith("/app/records?")) {
            return (
              <a
                href={href}
                className={styles.citation}
                onClick={(e) => {
                  e.preventDefault();
                  onCitationClick(href);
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
