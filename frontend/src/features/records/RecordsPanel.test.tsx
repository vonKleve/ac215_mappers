import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Outlet, Route, Routes } from "react-router";
import type { RecordPage } from "@/api/endpoints";
import type { LoadedRecords, SessionData } from "@/session/SessionData";
import { recordLink } from "./recordLink";
import { RecordsPanel } from "./RecordsPanel";

vi.mock("@/api/endpoints", () => ({ getRecordTypes: vi.fn(), getRecordPage: vi.fn() }));
import { getRecordPage, getRecordTypes } from "@/api/endpoints";

// 120 observations, newest first, served 50 to a page like the API
const OBSERVATIONS = Array.from({ length: 120 }, (_, i) => ({
  id: `Observation/obs-${i}`,
  date: `2026-01-${String((i % 28) + 1).padStart(2, "0")}`,
  text: `Lab ${i}`,
}));
const PAGE = 50;

function servePage(_type: string, offset: number): Promise<RecordPage> {
  const next = offset + PAGE;
  return Promise.resolve({
    records: OBSERVATIONS.slice(offset, next),
    next_offset: next < OBSERVATIONS.length ? next : null,
  });
}

// Stands in for AppPage: it owns the session data and hands it to the panel through the outlet
function Layout({ initialRecords }: { initialRecords: Record<string, LoadedRecords> }) {
  const [recordTypes, setRecordTypes] = useState<string[] | null>(["Condition", "Observation"]);
  const [loadedRecords, setLoadedRecords] = useState(initialRecords);
  const [lastRecordType, setLastRecordType] = useState("");
  const data = {
    recordTypes, setRecordTypes, loadedRecords, setLoadedRecords, lastRecordType, setLastRecordType,
  } as SessionData;
  return <Outlet context={data} />;
}

function renderRecords(url: string, initialRecords: Record<string, LoadedRecords> = {}) {
  render(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route element={<Layout initialRecords={initialRecords} />}>
          <Route path="/app/records" element={<RecordsPanel />} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
  return userEvent.setup();
}

const citedRow = () => screen.getByRole("row", { current: true });

beforeEach(() => {
  vi.mocked(getRecordTypes).mockReset();
  vi.mocked(getRecordPage).mockReset().mockImplementation(servePage);
});

describe("RecordsPanel", () => {
  it("opens the type in the URL and shows its first page", async () => {
    renderRecords("/app/records?type=Observation");

    expect(await screen.findByText("50 records loaded, newest first.")).toBeInTheDocument();
    expect(getRecordPage).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("row", { current: true })).not.toBeInTheDocument();
  });

  it("marks and scrolls to a cited record on the first page", async () => {
    const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
    renderRecords(recordLink("Observation/obs-3"));

    expect(within(await screen.findByRole("row", { current: true })).getByText("Lab 3")).toBeInTheDocument();
    expect(getRecordPage).toHaveBeenCalledTimes(1);
    expect(scroll).toHaveBeenCalledWith({ block: "center" });
    scroll.mockRestore();
  });

  it("loads more pages until it finds an older cited record", async () => {
    renderRecords(recordLink("Observation/obs-110"));

    expect(within(await screen.findByRole("row", { current: true })).getByText("Lab 110")).toBeInTheDocument();
    expect(vi.mocked(getRecordPage).mock.calls).toEqual([["Observation", 0], ["Observation", 50], ["Observation", 100]]);
    expect(screen.getByText("120 records loaded, newest first.")).toBeInTheDocument();
  });

  it("searches the pages already loaded in this session first", async () => {
    renderRecords(recordLink("Observation/obs-60"), {
      Observation: { records: OBSERVATIONS.slice(0, 100), nextOffset: 100 },
    });

    expect(within(citedRow()).getByText("Lab 60")).toBeInTheDocument();
    expect(getRecordPage).not.toHaveBeenCalled();
  });

  it("says so when the cited record is not in the list", async () => {
    renderRecords(recordLink("Observation/missing"));

    expect(
      await screen.findByText("Observation/missing is not among this patient's Observation records."),
    ).toBeInTheDocument();
    expect(getRecordPage).toHaveBeenCalledTimes(3);
    expect(screen.queryByRole("row", { current: true })).not.toBeInTheDocument();
  });

  it("stops searching when a page fails, and shows the error", async () => {
    vi.mocked(getRecordPage)
      .mockImplementationOnce(servePage)
      .mockRejectedValueOnce(new Error("HAPI is down"));
    renderRecords(recordLink("Observation/obs-110"));

    expect(await screen.findByText("HAPI is down")).toBeInTheDocument();
    expect(getRecordPage).toHaveBeenCalledTimes(2);
    expect(screen.queryByText(/^Finding/)).not.toBeInTheDocument();
  });

  it("drops the cited record when the user picks another type", async () => {
    const user = renderRecords(recordLink("Observation/obs-3"));
    await screen.findByRole("row", { current: true });

    await user.selectOptions(screen.getByLabelText("Record type"), "Condition");
    await user.selectOptions(screen.getByLabelText("Record type"), "Observation");
    expect(await screen.findByText("Lab 3")).toBeInTheDocument();
    expect(screen.queryByRole("row", { current: true })).not.toBeInTheDocument();
  });

  it("loads the next page once when More is clicked", async () => {
    const user = renderRecords("/app/records?type=Observation");
    await user.click(await screen.findByRole("button", { name: "More" }));

    expect(await screen.findByText("100 records loaded, newest first.")).toBeInTheDocument();
    expect(new Set(screen.getAllByRole("row").map((r) => r.textContent)).size).toBe(101); // header + 100
  });
});
