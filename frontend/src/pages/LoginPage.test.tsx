import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { AuthProvider } from "@/auth/AuthContext";
import { ApiError } from "@/api/client";
import { LoginPage } from "./LoginPage";

vi.mock("@/api/endpoints", () => ({ login: vi.fn() }));
import { login } from "@/api/endpoints";

const session = { token: "tok", role: "patient" as const, patient_id: "p1", label: "Ann Lee" };

function renderLogin() {
  render(
    <MemoryRouter initialEntries={["/login"]}>
      <AuthProvider>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/app/chat" element={<p>Chat screen</p>} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
  return userEvent.setup();
}

beforeEach(() => {
  vi.mocked(login).mockReset();
});

describe("LoginPage", () => {
  it("asks a patient for an ID and a password", async () => {
    const user = renderLogin();
    expect(screen.getByLabelText("Patient ID")).toBeInTheDocument();

    await user.type(screen.getByLabelText("Password"), "secret");
    await user.click(screen.getByRole("button", { name: "Log in" }));
    expect(screen.getByText("Enter your patient ID.")).toBeInTheDocument();

    await user.type(screen.getByLabelText("Patient ID"), "p1");
    await user.clear(screen.getByLabelText("Password"));
    await user.click(screen.getByRole("button", { name: "Log in" }));
    expect(screen.getByText("Enter your password.")).toBeInTheDocument();
    expect(login).not.toHaveBeenCalled();
  });

  it("shows only the password field to an admin", async () => {
    const user = renderLogin();
    await user.click(screen.getByLabelText("Admin"));

    expect(screen.queryByLabelText("Patient ID")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Password")).toBeInTheDocument();
  });

  it("logs an admin in without a patient ID", async () => {
    vi.mocked(login).mockResolvedValue({ ...session, role: "admin" });
    const user = renderLogin();
    await user.click(screen.getByLabelText("Admin"));
    await user.type(screen.getByLabelText("Password"), "admin-pass");
    await user.click(screen.getByRole("button", { name: "Log in" }));

    expect(login).toHaveBeenCalledWith("admin", null, "admin-pass");
  });

  it("shows the server's detail on a 401", async () => {
    vi.mocked(login).mockRejectedValue(new ApiError(401, { detail: "Wrong ID or password." }, null));
    const user = renderLogin();
    await user.type(screen.getByLabelText("Patient ID"), "p1");
    await user.type(screen.getByLabelText("Password"), "nope");
    await user.click(screen.getByRole("button", { name: "Log in" }));

    expect(await screen.findByText("Wrong ID or password.")).toBeInTheDocument();
    expect(screen.queryByText("Chat screen")).not.toBeInTheDocument();
  });

  it("opens the chat after a successful login", async () => {
    vi.mocked(login).mockResolvedValue(session);
    const user = renderLogin();
    await user.type(screen.getByLabelText("Patient ID"), " p1 ");
    await user.type(screen.getByLabelText("Password"), "secret");
    await user.click(screen.getByRole("button", { name: "Log in" }));

    expect(await screen.findByText("Chat screen")).toBeInTheDocument();
    expect(login).toHaveBeenCalledWith("patient", "p1", "secret");
  });
});
