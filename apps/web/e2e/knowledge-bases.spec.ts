import { expect, test, type Page } from "@playwright/test";

import { expectAlert, run, signIn } from "./helpers";

/** A character profile for the stub embedding model the e2e stack runs. */
async function fillStubProfile(page: Page, chunkSize: string): Promise<void> {
  await page.getByLabel("Embedding model ID").fill("stub-embedder");
  await page.getByLabel("Model revision").fill("e2e");
  await page.getByLabel("Dimensions").fill("8");
  await page.getByLabel("Chunk unit").selectOption("characters");
  await page.getByLabel("Chunk size").fill(chunkSize);
  await page.getByLabel("Chunk overlap").fill("20");
}

test("knowledge bases, documents, and settings", async ({ browser }) => {
  test.setTimeout(120_000);
  const alice = await (await browser.newContext()).newPage();
  const bob = await (await browser.newContext()).newPage();
  alice.on("dialog", (dialog) => void dialog.accept());
  await signIn(alice, "erin", "Erin Editor");
  const bobId = await signIn(bob, "frank", "Frank Viewer");

  await alice.getByLabel("Name").fill(`Docs ${run}`);
  await alice.getByRole("button", { name: "Create" }).click();
  await alice.getByRole("link", { name: "Knowledge bases" }).click();
  await expect(alice.getByText("This workspace has no knowledge bases yet.")).toBeVisible();

  // Server-side validation reaches the form even when the browser allows it.
  await alice.getByLabel("Name", { exact: true }).fill("Handbook");
  await alice.getByLabel("Description").fill("Team reference");
  await fillStubProfile(alice, "200");
  await alice.getByLabel("Chunk overlap").fill("200");
  await alice.getByRole("button", { name: "Create" }).click();
  await expectAlert(alice, "chunk overlap must be smaller than chunk size");
  await alice.getByLabel("Chunk overlap").fill("20");
  await alice.getByRole("button", { name: "Create" }).click();
  await expect(alice.getByRole("heading", { name: "Handbook" })).toBeVisible();
  const kbUrl = alice.url();

  // Upload: the real worker indexes it and the page refreshes to "ready".
  await alice.getByLabel("PDF or TXT, up to 10 MiB").setInputFiles({
    name: "handbook.txt",
    mimeType: "text/plain",
    buffer: Buffer.from(
      "Vacation requests go to your manager.\n\nExpenses need receipts within 30 days.\n",
    ),
  });
  await alice.getByRole("button", { name: "Upload" }).click();
  await expect(alice.getByRole("status").filter({ hasText: "Queued handbook.txt" })).toBeVisible();
  const row = alice.getByRole("row", { name: /handbook\.txt/ });
  await expect(row.getByText("ready", { exact: true })).toBeVisible({ timeout: 60_000 });

  await alice.getByLabel("PDF or TXT, up to 10 MiB").setInputFiles({
    name: "script.sh",
    mimeType: "text/x-sh",
    buffer: Buffer.from("echo hi\n"),
  });
  await alice.getByRole("button", { name: "Upload" }).click();
  await expectAlert(alice, "Only .txt and .pdf files are supported");

  await row.getByRole("button", { name: "Reindex" }).click();
  await alice.getByRole("link", { name: "View job" }).click();
  await expect(alice.getByRole("heading", { name: "Ingestion job" })).toBeVisible();
  await expect(alice.getByText("succeeded", { exact: true })).toBeVisible({ timeout: 60_000 });
  await alice.goto(kbUrl);

  // Retrieval settings persist across reloads.
  await alice.getByRole("link", { name: "Settings" }).click();
  await alice.getByLabel("Results (top_k)").fill("7");
  // A wrapping label's name includes the selected option, so match its start.
  const strategy = alice.getByRole("combobox", { name: /^Strategy/ });
  await strategy.selectOption("hybrid");
  await alice.getByRole("button", { name: "Save retrieval settings" }).click();
  await expect(alice.getByText("Retrieval settings saved.")).toBeVisible();
  await alice.reload();
  await expect(alice.getByLabel("Results (top_k)")).toHaveValue("7");
  await expect(strategy).toHaveValue("hybrid");

  // A new indexing profile is a new immutable version.
  await expect(alice.getByRole("heading", { name: "Indexing profile (version 1)" })).toBeVisible();
  await alice.getByLabel("Chunk size").fill("400");
  await alice.getByRole("button", { name: "Publish new version" }).click();
  await expect(alice.getByText("Published version 2.", { exact: false })).toBeVisible();
  await expect(alice.getByRole("heading", { name: "Indexing profile (version 2)" })).toBeVisible();
  await expect(alice.getByRole("row", { name: /400 \/ 20 characters/ })).toBeVisible();

  await alice.getByLabel("Name", { exact: true }).fill("Handbook 2026");
  await alice.getByRole("button", { name: "Save", exact: true }).click();
  await expect(alice.getByRole("heading", { name: "Handbook 2026" })).toBeVisible();

  // Non-members cannot see the knowledge base or its settings.
  await bob.goto(kbUrl);
  await expect(bob.getByRole("heading", { name: "Not found" })).toBeVisible();
  await bob.goto(`${kbUrl}/settings`);
  await expect(bob.getByRole("heading", { name: "Not found" })).toBeVisible();

  // Viewers can read documents but not upload them.
  const workspaceUrl = kbUrl.replace(/\/knowledge-bases\/.*/, "");
  await alice.goto(`${workspaceUrl}/members`);
  const addForm = alice.locator("form").filter({
    has: alice.getByRole("button", { name: "Add member" }),
  });
  await addForm.getByLabel("User ID").fill(bobId);
  await addForm.getByRole("combobox", { name: /^Role/ }).selectOption("viewer");
  await alice.getByRole("button", { name: "Add member" }).click();
  await expect(alice.getByText("Member added.")).toBeVisible();
  await bob.goto(kbUrl);
  await expect(bob.getByRole("row", { name: /handbook\.txt/ })).toBeVisible();
  await bob.getByLabel("PDF or TXT, up to 10 MiB").setInputFiles({
    name: "viewer.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("Viewers cannot add this.\n"),
  });
  await bob.getByRole("button", { name: "Upload" }).click();
  await expectAlert(bob, "You do not have permission to do that in this workspace.");

  // A knowledge base with documents cannot be deleted until they are gone.
  await alice.goto(`${kbUrl}/settings`);
  await alice.getByRole("button", { name: "Delete knowledge base" }).click();
  await expectAlert(alice, "Delete its documents first, then wait for cleanup to finish.");
  await alice.goto(kbUrl);
  await alice.getByRole("row", { name: /handbook\.txt/ }).getByRole("button", { name: "Delete" }).click();
  await expect(alice.getByText("No documents yet.")).toBeVisible();
  await alice.getByRole("link", { name: "Settings" }).click();
  await expect(async () => {
    await alice.getByRole("button", { name: "Delete knowledge base" }).click();
    await expect(alice.getByText("This workspace has no knowledge bases yet.")).toBeVisible({
      timeout: 2_000,
    });
  }).toPass({ timeout: 60_000 });
});
