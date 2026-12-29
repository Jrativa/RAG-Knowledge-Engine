import { expect, test, type Page } from "@playwright/test";

import { expectAlert, run, signIn } from "./helpers";

async function upload(page: Page, name: string, text: string): Promise<void> {
  await page.getByLabel("PDF or TXT, up to 10 MiB").setInputFiles({
    name,
    mimeType: "text/plain",
    buffer: Buffer.from(text),
  });
  await page.getByRole("button", { name: "Upload" }).click();
  await expect(page.getByRole("status").filter({ hasText: `Queued ${name}` })).toBeVisible();
}

test("retrieval comparison and evaluations", async ({ browser }) => {
  test.setTimeout(120_000);
  const owner = await (await browser.newContext()).newPage();
  const viewer = await (await browser.newContext()).newPage();
  const errors: string[] = [];
  owner.on("pageerror", (error) => errors.push(error.message));
  await signIn(owner, "ivan", "Ivan Owner");
  const viewerId = await signIn(viewer, "judy", "Judy Viewer");

  await owner.getByLabel("Name").fill(`Evals ${run}`);
  await owner.getByRole("button", { name: "Create" }).click();
  await expect(owner).toHaveURL(/\/workspaces\/[0-9a-f-]{36}$/);
  const workspaceUrl = owner.url();
  await owner.getByRole("link", { name: "Knowledge bases" }).click();
  await expect(owner.getByRole("heading", { name: "Create a knowledge base" })).toBeVisible();
  await owner.getByLabel("Name", { exact: true }).fill("Policies");
  await owner.getByLabel("Embedding model ID").fill("stub-embedder");
  await owner.getByLabel("Model revision").fill("e2e");
  await owner.getByLabel("Dimensions").fill("8");
  await owner.getByLabel("Chunk unit").selectOption("characters");
  await owner.getByLabel("Chunk size").fill("300");
  await owner.getByLabel("Chunk overlap").fill("0");
  await owner.getByRole("button", { name: "Create" }).click();
  await expect(owner.getByRole("heading", { name: "Policies" })).toBeVisible();
  const kbUrl = owner.url();

  // Retrieved text must render as inert text, even when it looks like markup.
  await upload(owner, "rotation.txt", "Rotate API keys every ninety days and revoke the old key.\n");
  await upload(owner, "lunch.txt", "Lunch is served at noon <img src=x onerror=alert(1)> in the cafeteria.\n");
  for (const name of ["rotation.txt", "lunch.txt"]) {
    await expect(owner.getByRole("row", { name: new RegExp(name) }).getByText("ready", { exact: true })).toBeVisible({
      timeout: 60_000,
    });
  }

  await owner.getByRole("link", { name: "Search" }).click();
  await owner.getByLabel("Query").fill("lunch cafeteria noon");
  await owner.getByRole("button", { name: "Search" }).click();
  const a = owner.getByRole("region", { name: "Results A" });
  const b = owner.getByRole("region", { name: "Results B" });
  await expect(a.getByText(/^dense, strategy order, top 10/)).toBeVisible();
  await expect(b.getByText(/^hybrid, strategy order, top 10/)).toBeVisible();
  await expect(b.getByText("1. lunch.txt")).toBeVisible();
  await expect(b.getByText("<img src=x onerror=alert(1)>", { exact: false })).toBeVisible();
  await expect(owner.locator("img")).toHaveCount(0);

  // A dataset grades the rotation document for a rotation question.
  await owner.getByRole("link", { name: "Evaluations" }).click();
  await expect(owner.getByText("No evaluation datasets yet.")).toBeVisible();
  const rotationId = await owner
    .getByRole("checkbox", { name: /rotation\.txt/ })
    .getAttribute("value");
  await owner.getByLabel("Name", { exact: true }).fill("Key rotation");
  await owner.getByLabel("Cases (JSON, 1 to 12)").fill("[{");
  await owner.getByRole("button", { name: "Create dataset" }).click();
  await expectAlert(owner, "Cases must be valid JSON");
  await owner.getByLabel("Cases (JSON, 1 to 12)").fill(
    JSON.stringify([
      { id: "rotation", query: "How often do I rotate API keys?", relevance: { [rotationId ?? ""]: 3 } },
      { id: "lunch", query: "When is lunch served?", relevance: {} },
    ]),
  );
  await owner.getByRole("button", { name: "Create dataset" }).click();
  await expect(owner.getByRole("heading", { name: "Version 1", exact: true })).toBeVisible();
  const datasetUrl = owner.url();

  // Dense and hybrid are preselected. The run is queued for the evaluation
  // worker, and its page opens the report once it succeeds.
  await owner.getByRole("button", { name: "Run evaluation" }).click();
  await expect(owner).toHaveURL(/\/evaluations\/(runs|reports)\/[0-9a-f-]{36}$/);
  await expect(owner.getByRole("heading", { name: "Comparison" })).toBeVisible({ timeout: 60_000 });
  await expect(owner).toHaveURL(/\/evaluations\/reports\/[0-9a-f-]{36}$/);
  const reportUrl = owner.url();
  const comparison = owner.getByRole("table").first();
  await expect(comparison.getByRole("columnheader", { name: "recall_at_k" })).toBeVisible();
  // Every case has a graded or empty relevance set, so means are numbers.
  await expect(comparison.getByRole("row", { name: /^hybrid/ }).getByRole("cell").first()).toHaveText(/^\d\.\d{3}$/);
  await expect(owner.getByRole("rowheader", { name: /^dense/ })).toBeVisible();
  await expect(owner.getByRole("rowheader", { name: /^hybrid/ })).toBeVisible();
  await expect(owner.getByRole("heading", { name: "Cases: hybrid" })).toBeVisible();

  const download = owner.waitForEvent("download");
  await owner.getByRole("link", { name: "Export JSON" }).click();
  const file = await download;
  expect(file.suggestedFilename()).toMatch(/^evaluation-[0-9a-f-]{36}\.json$/);

  // Publishing keeps history: version 2 appears beside version 1.
  await owner.goto(datasetUrl);
  await owner.getByRole("button", { name: "Publish version" }).click();
  await expect(owner.getByRole("heading", { name: "Version 2", exact: true })).toBeVisible();
  await expect(owner.getByRole("link", { name: "v1" })).toBeVisible();

  // Viewers can read reports but not run evaluations.
  await viewer.goto(reportUrl);
  await expect(viewer.getByRole("heading", { name: "Not found" })).toBeVisible();
  await owner.goto(`${workspaceUrl}/members`);
  const addForm = owner.locator("form", { has: owner.getByRole("button", { name: "Add member" }) });
  await addForm.getByLabel("User ID").fill(viewerId);
  await addForm.getByRole("button", { name: "Add member" }).click();
  await expect(owner.getByText("Member added.")).toBeVisible();
  await viewer.goto(reportUrl);
  await expect(viewer.getByRole("heading", { name: "Comparison" })).toBeVisible();
  await viewer.goto(datasetUrl);
  await viewer.getByRole("button", { name: "Run evaluation" }).click();
  await expectAlert(viewer, "You do not have permission to do that in this workspace.");
  await viewer.goto(`${kbUrl}/search`);
  await viewer.getByLabel("Query").fill("rotate keys");
  await viewer.getByRole("button", { name: "Search" }).click();
  // The stub embeddings carry no meaning; hybrid fusion ranks the lexical match first.
  await expect(viewer.getByRole("region", { name: "Results B" }).getByText("1. rotation.txt")).toBeVisible();

  expect(errors).toEqual([]);
});
