import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { AuthProvider } from "@/auth/AuthContext";
import { SignUpPage } from "./SignUpPage";

vi.mock("@/api/endpoints", () => ({ createPatient: vi.fn(), login: vi.fn() }));
import { createPatient, login } from "@/api/endpoints";

const PASSWORD = "a-long-enough-pass"; // 18 characters; the minimum is 15

function renderSignUp() {
  const { container } = render(
    <MemoryRouter initialEntries={["/signup"]}>
      <AuthProvider>
        <Routes>
          <Route path="/signup" element={<SignUpPage />} />
          <Route path="/app/chat" element={<p>Chat screen</p>} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
  return { user: userEvent.setup(), form: container.querySelector("form")! };
}

async function fillDetails(user: ReturnType<typeof userEvent.setup>, password: string, confirm: string) {
  await user.type(screen.getByLabelText("Given name"), "Ann");
  await user.type(screen.getByLabelText("Family name"), "Lee");
  await user.type(screen.getByLabelText("Birth date"), "1990-05-17");
  await user.type(screen.getByLabelText("Password"), password);
  await user.type(screen.getByLabelText("Confirm password"), confirm);
}

beforeEach(() => {
  vi.mocked(createPatient).mockReset();
  vi.mocked(login).mockReset();
});

describe("SignUpPage", () => {
  it("rejects a password shorter than 15 characters without calling the API", async () => {
    const { user, form } = renderSignUp();
    await fillDetails(user, "too-short", "too-short");
    // fireEvent skips the browser's own minLength check, so the page's message is what shows
    fireEvent.submit(form);

    expect(await screen.findByText("Use 15 to 128 characters.")).toBeInTheDocument();
    expect(createPatient).not.toHaveBeenCalled();
  });

  it("rejects a confirmation that does not match without calling the API", async () => {
    const { user, form } = renderSignUp();
    await fillDetails(user, PASSWORD, PASSWORD + "x");
    fireEvent.submit(form);

    expect(await screen.findByText("The passwords do not match.")).toBeInTheDocument();
    expect(createPatient).not.toHaveBeenCalled();
  });

  it("logs in with the new ID and password after creating the patient", async () => {
    vi.mocked(createPatient).mockResolvedValue({ patient_id: "new-id", label: "Ann Lee" });
    vi.mocked(login).mockResolvedValue({ token: "tok", role: "patient", patient_id: "new-id", label: "Ann Lee" });
    const { user } = renderSignUp();
    await fillDetails(user, PASSWORD, PASSWORD);
    await user.click(screen.getByRole("button", { name: "Create patient" }));

    expect(await screen.findByText("Chat screen")).toBeInTheDocument();
    expect(createPatient).toHaveBeenCalledWith({
      given: "Ann", family: "Lee", birth_date: "1990-05-17", gender: "female", password: PASSWORD,
    });
    expect(login).toHaveBeenCalledWith("patient", "new-id", PASSWORD);
  });
});
