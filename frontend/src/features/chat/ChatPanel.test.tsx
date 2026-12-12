import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Outlet, Route, Routes, useLocation } from "react-router";
import { ApiError } from "@/api/client";
import type { ChatMessage } from "@/api/endpoints";
import type { SessionData } from "@/session/SessionData";
import { ChatPanel } from "./ChatPanel";

vi.mock("@/api/endpoints", () => ({ ask: vi.fn() }));
import { ask } from "@/api/endpoints";

// Stands in for AppPage: it owns the chat state and hands it to the panel through the outlet
function Layout({ initial }: { initial: ChatMessage[] }) {
  const [messages, setMessages] = useState(initial);
  const data = { messages, setMessages } as SessionData;
  return <Outlet context={data} />;
}

function RecordsStub() {
  const { pathname, search } = useLocation();
  return <p>Records at {pathname + search}</p>;
}

function renderChat(initial: ChatMessage[] = [], fakeTimers = false) {
  render(
    <MemoryRouter initialEntries={["/app/chat"]}>
      <Routes>
        <Route element={<Layout initial={initial} />}>
          <Route path="/app/chat" element={<ChatPanel />} />
          <Route path="/app/records" element={<RecordsStub />} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
  // With fake timers user-event must not wait on them between keystrokes
  return fakeTimers ? userEvent.setup({ delay: null }) : userEvent.setup();
}

async function sendQuestion(user: ReturnType<typeof userEvent.setup>, text = "What are my results?") {
  await user.type(screen.getByPlaceholderText("Ask about this patient's records..."), text);
  await user.click(screen.getByRole("button", { name: "Send" }));
}

beforeEach(() => {
  vi.mocked(ask).mockReset();
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("ChatPanel", () => {
  it("shows a prompt when the chat is empty", () => {
    renderChat();
    expect(screen.getAllByText("Ask about this patient's records...")[0]).toBeInTheDocument();
  });

  it("shows a loading indicator while waiting for the answer", async () => {
    vi.mocked(ask).mockReturnValue(new Promise(() => {})); // never answers
    const user = renderChat();
    await sendQuestion(user);

    expect(screen.getByText("What are my results?")).toBeInTheDocument();
    expect(screen.getByText("Searching the record...")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  });

  it("shows an error banner when the call fails", async () => {
    vi.mocked(ask).mockRejectedValue(new ApiError(502, { detail: "Model unavailable" }, "t-1"));
    const user = renderChat();
    await sendQuestion(user);

    expect(await screen.findByText("Model unavailable (trace ID t-1)")).toBeInTheDocument();
    expect(screen.queryByText("Searching the record...")).not.toBeInTheDocument();
  });

  it("sends the whole conversation so far", async () => {
    vi.mocked(ask).mockResolvedValue("ok");
    const user = renderChat([
      { role: "user", content: "Hi" },
      { role: "assistant", content: "Hello" },
    ]);
    await sendQuestion(user, "And now?");

    expect(ask).toHaveBeenCalledWith([
      { role: "user", content: "Hi" },
      { role: "assistant", content: "Hello" },
      { role: "user", content: "And now?" },
    ]);
  });

  it("turns a citation into a link that opens that record in Records", async () => {
    const user = renderChat([
      { role: "user", content: "Any labs?" },
      { role: "assistant", content: "Yes, see [Observation/123]." },
    ]);

    await user.click(screen.getByRole("link", { name: "Observation/123" }));
    expect(
      screen.getByText("Records at /app/records?type=Observation&record=Observation%2F123"),
    ).toBeInTheDocument();
  });

  it("makes one link per record when a bracket cites several", async () => {
    const user = renderChat([
      { role: "assistant", content: "LDL fell [Observation/a-1, Observation/b-2; Condition/c-3]." },
    ]);

    expect(screen.getAllByRole("link").map((a) => a.textContent)).toEqual([
      "Observation/a-1", "Observation/b-2", "Condition/c-3",
    ]);
    await user.click(screen.getByRole("link", { name: "Condition/c-3" }));
    expect(screen.getByText("Records at /app/records?type=Condition&record=Condition%2Fc-3")).toBeInTheDocument();
  });

  it("leaves brackets that are not citations as text", () => {
    renderChat([{ role: "assistant", content: "Normal range [3.5 to 5.0] and [see notes]." }]);
    expect(screen.queryAllByRole("link")).toHaveLength(0);
  });

  it("shows a Markdown table as a table, with its citations as links", () => {
    renderChat([{
      role: "assistant",
      content: [
        "Here is your history:",
        "",
        "| Date | LDL |",
        "| :--- | ---: |",
        "| 2026-06-17 | 107.44 mg/dL [Observation/a-1] |",
        "| 2025-06-17 | 117.48 mg/dL |",
      ].join("\n"),
    }]);

    const table = screen.getByRole("table");
    expect(screen.getAllByRole("columnheader").map((th) => th.textContent)).toEqual(["Date", "LDL"]);
    expect(screen.getAllByRole("row")).toHaveLength(3);
    expect(table).toContainElement(screen.getByRole("link", { name: "Observation/a-1" }));
    expect(screen.queryByText(/\| :---/)).not.toBeInTheDocument();
  });
});

describe("ChatPanel typed-out answers", () => {
  const ANSWER = "Your hemoglobin is normal, see [Observation/123]. ".repeat(20).trim();

  it("reveals a new answer progressively and ends with all of it", async () => {
    // user-event waits on real timers, so the question is sent first; the clock is faked only while
    // the answer is pending
    let answer!: (text: string) => void;
    vi.mocked(ask).mockReturnValue(new Promise<string>((resolve) => { answer = resolve; }));
    const user = renderChat();
    await sendQuestion(user);
    vi.useFakeTimers();
    await act(async () => { answer(ANSWER); });

    // First frames: only the start of the answer
    await act(async () => { await vi.advanceTimersByTimeAsync(20); });
    const bubble = () => document.querySelector("[class*=assistantBubble]")!.textContent!;
    expect(bubble().length).toBeGreaterThan(0);
    expect(bubble().length).toBeLessThan(ANSWER.length);
    expect(screen.queryAllByRole("link").length).toBeLessThan(20);

    // Done within the 2 s cap, rendered through the citation renderer
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(screen.getAllByRole("link", { name: "Observation/123" })).toHaveLength(20);
    expect(bubble()).toContain("Your hemoglobin is normal, see Observation/123.");
  });

  it("shows the answer at once when the user prefers reduced motion", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({ matches: query.includes("reduce"), media: query }));
    vi.mocked(ask).mockResolvedValue(ANSWER);
    const user = renderChat();
    await sendQuestion(user);

    expect(await screen.findAllByRole("link", { name: "Observation/123" })).toHaveLength(20);
  });

  it("shows earlier messages in full on first render", () => {
    renderChat([{ role: "assistant", content: ANSWER }]);
    expect(screen.getAllByRole("link", { name: "Observation/123" })).toHaveLength(20);
  });
});
