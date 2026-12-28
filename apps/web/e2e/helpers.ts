import { expect, type Page } from "@playwright/test";

export const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/;
export const run = Date.now().toString(36);

/** Sign in through the dashboard and the development issuer's form. */
export async function signIn(page: Page, subject: string, name: string): Promise<string> {
  await page.goto("/workspaces");
  await expect(page).toHaveURL(/\/signin\?returnTo=%2Fworkspaces/);
  await page.getByRole("link", { name: "Sign in" }).click();
  await page.getByLabel("Subject").fill(`${subject}-${run}`);
  await page.getByLabel("Email").fill(`${subject}-${run}@example.test`);
  await page.getByLabel("Display name").fill(name);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Workspaces" })).toBeVisible();
  await expect(page.getByText(name)).toBeVisible();
  const id = await page.locator("header code").textContent();
  expect(id).toMatch(UUID);
  return id ?? "";
}

export async function signOut(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByText("You are signed out.")).toBeVisible();
}

/** Next.js also renders a route announcer with role=alert, so match the text. */
export async function expectAlert(page: Page, text: string): Promise<void> {
  await expect(page.getByRole("alert").filter({ hasText: text })).toBeVisible();
}
