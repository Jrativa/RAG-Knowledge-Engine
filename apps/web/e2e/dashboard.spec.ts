import { expect, test } from "@playwright/test";

import { run, signIn, signOut } from "./helpers";

test("workspaces and members across two people", async ({ browser }) => {
  const errors: string[] = [];
  const alice = await (await browser.newContext()).newPage();
  const bob = await (await browser.newContext()).newPage();
  // Hydration must survive the nonce-based CSP: fail on any violation or
  // uncaught script error. Expected 404 responses are not counted.
  for (const page of [alice, bob]) {
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("console", (message) => {
      if (message.type() === "error" && /Content Security Policy/i.test(message.text())) {
        errors.push(message.text());
      }
    });
  }

  const bobId = await signIn(bob, "bob", "Bob Builder");
  await signIn(alice, "alice", "Alice Admin");

  // Create and rename a workspace.
  await alice.getByLabel("Name").fill(`Acme ${run}`);
  await alice.getByRole("button", { name: "Create" }).click();
  await expect(alice.getByRole("heading", { name: `Acme ${run}` })).toBeVisible();
  const workspaceUrl = alice.url();
  await alice.getByLabel("Name").fill(`Acme Labs ${run}`);
  await alice.getByRole("button", { name: "Rename" }).click();
  await expect(alice.getByText("Workspace renamed.")).toBeVisible();
  await expect(alice.getByRole("heading", { name: `Acme Labs ${run}` })).toBeVisible();

  // Bob cannot see it before he is a member.
  await bob.goto(workspaceUrl);
  await expect(bob.getByRole("heading", { name: "Not found" })).toBeVisible();

  // Add Bob as an editor, then make him a viewer.
  await alice.getByRole("link", { name: "Members" }).click();
  const addForm = alice.locator("form", { has: alice.getByRole("button", { name: "Add member" }) });
  await addForm.getByLabel("User ID").fill(bobId);
  await addForm.getByLabel("Role").selectOption("editor");
  await addForm.getByRole("button", { name: "Add member" }).click();
  await expect(alice.getByText("Member added.")).toBeVisible();
  const bobRow = alice.getByRole("row", { name: new RegExp(bobId) });
  await expect(bobRow.getByRole("cell").nth(1)).toHaveText("editor");
  await bobRow.getByLabel("Role").selectOption("viewer");
  await bobRow.getByRole("button", { name: "Change role" }).click();
  await expect(alice.getByText("Role updated.")).toBeVisible();
  await expect(bobRow.getByRole("cell").nth(1)).toHaveText("viewer");

  // A duplicate add is refused by the server and explained.
  await addForm.getByLabel("User ID").fill(bobId);
  await addForm.getByRole("button", { name: "Add member" }).click();
  await expect(addForm.getByRole("alert")).toBeVisible();

  // Bob now sees the workspace, but a viewer cannot rename it.
  await bob.goto("/workspaces");
  await bob.getByRole("link", { name: `Acme Labs ${run}` }).click();
  await bob.getByLabel("Name").fill("Hijacked");
  await bob.getByRole("button", { name: "Rename" }).click();
  await expect(
    bob.getByText("You do not have permission to do that in this workspace."),
  ).toBeVisible();

  // Remove Bob; he loses access.
  // The confirmation runs in client code, so seeing it proves hydration.
  let confirmed = false;
  alice.once("dialog", (dialog) => {
    confirmed = true;
    void dialog.accept();
  });
  await alice
    .getByRole("row", { name: new RegExp(bobId) })
    .getByRole("button", { name: "Remove" })
    .click();
  // The row, and its form, disappear once the server confirms the removal.
  await expect(alice.getByRole("row", { name: new RegExp(bobId) })).toHaveCount(0);
  expect(confirmed).toBe(true);
  await bob.goto(workspaceUrl);
  await expect(bob.getByRole("heading", { name: "Not found" })).toBeVisible();

  await signOut(alice);
  await alice.goto("/workspaces");
  await expect(alice).toHaveURL(/\/signin/);
  expect(errors).toEqual([]);
});

test("sessions and sign-out are protected", async ({ page, request }) => {
  // Cookies are HttpOnly, so page scripts cannot read the access token.
  await signIn(page, "carol", "Carol");
  expect(await page.evaluate(() => document.cookie)).toBe("");
  const cookies = await page.context().cookies();
  const session = cookies.find((cookie) => cookie.name === "ke_session");
  expect(session?.httpOnly).toBe(true);
  expect(session?.sameSite).toBe("Lax");

  // Another site cannot sign the user out.
  const crossSite = await request.post("/auth/logout", {
    headers: { origin: "https://evil.example.test", "sec-fetch-site": "cross-site" },
    maxRedirects: 0,
  });
  expect(crossSite.status()).toBe(403);

  // Pages carry a nonce-based CSP and are not cached.
  const response = await page.goto("/workspaces");
  expect(response?.headers()["content-security-policy"]).toContain("'strict-dynamic'");
  expect(response?.headers()["cache-control"]).toContain("no-store");

  // A forged session cookie is ignored.
  await page.context().clearCookies();
  await page.context().addCookies([
    { ...session!, value: "forged.value.that.is.not.valid" },
  ]);
  await page.goto("/workspaces");
  await expect(page).toHaveURL(/\/signin/);

  // Open redirects after sign-in are neutralized.
  await page.goto("/signin?returnTo=https://evil.example.test");
  await expect(page.getByRole("link", { name: "Sign in" })).toHaveAttribute(
    "href",
    "/auth/login?returnTo=%2Fworkspaces",
  );
});
