import { readFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { expect, type APIRequestContext, type Page } from "@playwright/test";

// app's own port: nginx forwards only the UI's routes, and not uploads (frontend/nginx)
export const API_URL = process.env.MAP_E2E_API_URL ?? "http://localhost:8000/api/v1";
export const FIXTURE = new URL("../fixtures/bundle.json", import.meta.url);

// 15 to 128 characters; each test patient gets its own
export const newPassword = () => `e2e-${randomUUID()}`;

/** A new patient with the fixture's records loaded, made through app's API. */
export async function patientWithRecords(request: APIRequestContext): Promise<{ id: string; password: string }> {
  const password = newPassword();
  const created = await request.post(`${API_URL}/patients`, {
    data: { given: "Ada", family: "E2E", birth_date: "1980-01-01", gender: "female", password },
  });
  expect(created.status(), await created.text()).toBe(201);
  const id = (await created.json()).patient_id as string;

  const login = await request.post(`${API_URL}/auth/login`, { data: { role: "patient", patient_id: id, password } });
  expect(login.ok(), await login.text()).toBeTruthy();
  const token = (await login.json()).token as string;

  const upload = await request.post(`${API_URL}/me/documents`, {
    params: { file_name: "bundle.json" },
    data: readFileSync(FIXTURE),
    headers: { "X-MAP-Session": token, "Content-Type": "application/fhir+json" },
    timeout: 120_000,
  });
  expect(upload.status(), await upload.text()).toBe(201);
  expect((await upload.json()).loaded.Condition).toBe(2);
  return { id, password };
}

/** Log in through the login form as a patient. */
export async function logIn(page: Page, id: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Patient ID").fill(id);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Log in" }).click();
}
