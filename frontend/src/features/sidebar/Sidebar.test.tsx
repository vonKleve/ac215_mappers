import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import type { Role } from "@/api/endpoints";
import { Sidebar } from "./Sidebar";

vi.mock("@/api/endpoints", () => ({ listPatients: vi.fn(), switchPatient: vi.fn() }));
vi.mock("@/auth/AuthContext", () => ({ useAuth: vi.fn() }));
import { listPatients } from "@/api/endpoints";
import { useAuth } from "@/auth/AuthContext";

function signInAs(role: Role) {
  vi.mocked(useAuth).mockReturnValue({
    isAuthenticated: true, role, patientId: "p1", label: "Ann Lee", login: vi.fn(), logout: vi.fn(),
  });
}

beforeEach(() => {
  vi.mocked(listPatients).mockReset();
});

describe("Sidebar", () => {
  it("gives an admin a picker filled from the patient list", async () => {
    signInAs("admin");
    vi.mocked(listPatients).mockResolvedValue([
      { patient_id: "p1", label: "Ann Lee" },
      { patient_id: "p2", label: "Bob Ray" },
    ]);
    render(<Sidebar />);

    expect(await screen.findByRole("option", { name: "Bob Ray" })).toBeInTheDocument();
    expect(screen.getByLabelText("Patient")).toHaveValue("p1");
    expect(screen.getByText("admin")).toBeInTheDocument();
  });

  it("shows no picker to a patient and does not list patients", () => {
    signInAs("patient");
    render(<Sidebar />);

    expect(screen.queryByLabelText("Patient")).not.toBeInTheDocument();
    expect(screen.getByText("Patient ID: p1")).toBeInTheDocument();
    expect(listPatients).not.toHaveBeenCalled();
  });
});
