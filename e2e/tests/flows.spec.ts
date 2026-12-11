import { expect, test } from "@playwright/test";
import { logIn, newPassword, patientWithRecords } from "./helpers";

test("sign up lands in the chat as the new patient, and log out returns to the login", async ({ page }) => {
  const password = newPassword();
  await page.goto("/signup");
  await page.getByLabel("Given name").fill("Grace");
  await page.getByLabel("Family name").fill("Signup");
  await page.getByLabel("Birth date").fill("1975-06-15");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByLabel("Confirm password").fill(password);
  await page.getByRole("button", { name: "Create patient" }).click();

  // In the chat, signed in; the banner shows the new ID, which the sidebar shows too
  await expect(page).toHaveURL(/\/app\/chat$/);
  await expect(page.getByText("Signed in as")).toContainText("Signup");
  const id = (await page.getByText(/^Patient ID:/).innerText()).replace("Patient ID:", "").trim();
  expect(id).toMatch(/^[0-9a-f-]{36}$/);
  await expect(page.getByText("Your patient was created")).toContainText(id);

  await page.getByRole("button", { name: "Log out" }).click();
  await expect(page).toHaveURL(/\/login/);
  await expect(page.getByRole("button", { name: "Log in" })).toBeVisible();
});

test("a wrong password shows an error and stays on the login", async ({ page, request }) => {
  const { id } = await patientWithRecords(request);
  await logIn(page, id, "not-the-password-at-all");

  await expect(page.getByText(/incorrect|invalid|wrong/i)).toBeVisible();
  await expect(page).toHaveURL(/\/login/);
});

// One login for the chat and the Records tab: nginx allows a few logins per minute per IP
test("records are listed, and a question gets a cited answer whose citation opens that record", async ({ page, request }) => {
  const { id, password } = await patientWithRecords(request);
  await logIn(page, id, password);
  await expect(page).toHaveURL(/\/app\/chat$/);

  await test.step("the Records tab lists the uploaded records", async () => {
    await page.getByRole("link", { name: "Records" }).click();
    await page.getByLabel("Record type").selectOption("Condition");
    await expect(page.getByRole("cell", { name: "Essential hypertension" })).toBeVisible();
    await expect(page.getByRole("cell", { name: "Diabetes mellitus type 2" })).toBeVisible();
    await page.getByRole("link", { name: "Chat" }).click();
  });

  await page.getByPlaceholder("Ask about this patient's records...").fill("What conditions do I have?");
  await page.getByRole("button", { name: "Send" }).click();

  // The stub answers with one citation, [ResourceType/id]; the chat renders it as a link
  const citation = page.getByRole("link", { name: /^[A-Z][A-Za-z]+\/[\w.-]+$/ });
  await expect(citation).toBeVisible();
  const cited = (await citation.innerText()).trim();
  const [type] = cited.split("/");

  await citation.click();
  await expect(page).toHaveURL(new RegExp(`/app/records\\?type=${type}&record=${encodeURIComponent(cited)}$`));
  await expect(page.getByLabel("Record type")).toHaveValue(type!);
  // The cited record is marked and scrolled into view
  const citedRow = page.locator("tr[aria-current=true]");
  await expect(citedRow.getByRole("cell", { name: cited, exact: true })).toBeVisible();
});
