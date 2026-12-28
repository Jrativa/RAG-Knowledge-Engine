import { expect, test } from "@playwright/test";

import { expectAlert, run, signIn } from "./helpers";

const apiUrl = process.env.KE_E2E_API_URL ?? "http://127.0.0.1:18000";

test("service accounts and one-time API keys", async ({ browser, request }) => {
  const owner = await (await browser.newContext()).newPage();
  const editor = await (await browser.newContext()).newPage();
  owner.on("dialog", (dialog) => void dialog.accept());
  await signIn(owner, "grace", "Grace Owner");
  const editorId = await signIn(editor, "heidi", "Heidi Editor");

  await owner.getByLabel("Name").fill(`Keys ${run}`);
  await owner.getByRole("button", { name: "Create" }).click();
  await expect(owner).toHaveURL(/\/workspaces\/[0-9a-f-]{36}$/);
  const workspaceUrl = owner.url();
  const workspaceId = workspaceUrl.split("/").pop() ?? "";
  await owner.getByRole("link", { name: "Service accounts" }).click();
  await expect(owner.getByText("No service accounts yet.")).toBeVisible();

  await owner.getByLabel("Name", { exact: true }).fill("Search bot");
  await owner.getByRole("button", { name: "Create service account" }).click();
  await expect(owner).toHaveURL(/\/service-accounts\/[0-9a-f-]{36}$/);
  await expect(owner.getByLabel("Name", { exact: true })).toHaveValue("Search bot");
  const accountUrl = owner.url();

  // Issuing requires at least one scope, checked again on the server.
  const issueForm = owner.locator("form", { has: owner.getByRole("button", { name: "Issue key" }) });
  for (const box of await issueForm.getByRole("checkbox").all()) {
    await box.uncheck();
  }
  await issueForm.getByRole("button", { name: "Issue key" }).click();
  await expectAlert(owner, "Choose at least one scope");

  await issueForm.getByRole("checkbox", { name: /workspace:read/ }).check();
  await issueForm.getByLabel("Expires in days").fill("7");
  await issueForm.getByRole("button", { name: "Issue key" }).click();
  const secret = owner.getByLabel("New API key");
  await expect(secret).toBeVisible();
  const apiKey = await secret.inputValue();
  expect(apiKey.length).toBeGreaterThan(20);
  const keyRow = owner.getByRole("row", { name: /workspace:read/ });
  await expect(keyRow.getByRole("cell", { name: "active" })).toBeVisible();

  // The key works against the API, bound to this workspace and scope.
  const me = await request.get(`${apiUrl}/v1/me`, {
    headers: { Authorization: `Bearer ${apiKey}` },
  });
  expect(me.status()).toBe(200);
  expect(await me.json()).toMatchObject({
    type: "service_account",
    workspace_id: workspaceId,
    scopes: ["workspace:read"],
  });

  // The bearer value is never shown again.
  await owner.reload();
  await expect(owner.getByLabel("New API key")).toHaveCount(0);
  expect(await owner.content()).not.toContain(apiKey);

  // A suspended account cannot get new keys.
  await owner.getByLabel("Status").selectOption("suspended");
  await owner.getByRole("button", { name: "Save account" }).click();
  await expect(owner.getByText("Service account saved.")).toBeVisible();
  await issueForm.getByRole("button", { name: "Issue key" }).click();
  await expectAlert(owner, "Reactivate the account before issuing keys.");
  const suspended = await request.get(`${apiUrl}/v1/me`, {
    headers: { Authorization: `Bearer ${apiKey}` },
  });
  expect(suspended.status()).toBe(401);
  await owner.getByLabel("Status").selectOption("active");
  await owner.getByRole("button", { name: "Save account" }).click();
  await expect(owner.getByText("Service account saved.")).toBeVisible();

  // Revocation takes effect immediately.
  await keyRow.getByRole("button", { name: "Revoke" }).click();
  await expect(keyRow.getByRole("cell", { name: "revoked" })).toBeVisible();
  const revoked = await request.get(`${apiUrl}/v1/me`, {
    headers: { Authorization: `Bearer ${apiKey}` },
  });
  expect(revoked.status()).toBe(401);

  // Non-members get 404; editors are told that only admins manage keys.
  await editor.goto(accountUrl);
  await expect(editor.getByRole("heading", { name: "Not found" })).toBeVisible();
  await owner.goto(`${workspaceUrl}/members`);
  const addForm = owner.locator("form", { has: owner.getByRole("button", { name: "Add member" }) });
  await addForm.getByLabel("User ID").fill(editorId);
  await addForm.getByRole("combobox", { name: /^Role/ }).selectOption("editor");
  await addForm.getByRole("button", { name: "Add member" }).click();
  await expect(owner.getByText("Member added.")).toBeVisible();
  for (const url of [`${workspaceUrl}/service-accounts`, accountUrl]) {
    await editor.goto(url);
    await expect(
      editor.getByText("Only workspace owners and admins can manage service accounts and API keys."),
    ).toBeVisible();
  }
});
