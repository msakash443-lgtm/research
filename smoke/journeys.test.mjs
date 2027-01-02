// X.301.2: key journeys in a real browser against a running, migrated stack. See "Browser smoke checks" in docs/TESTING.md.
// Run with: SMOKE_BASE_URL=http://127.0.0.1:8000 node --test smoke/journeys.test.mjs
// It creates accounts and a project through the development sign-in: never point it at a deployment people use.
import test, { after, before } from "node:test";
import assert from "node:assert/strict";
import { chromium } from "playwright";

const BASE = process.env.SMOKE_BASE_URL;
if (!BASE) throw new Error("Set SMOKE_BASE_URL to the address of a disposable stack.");
const WAIT_MS = 15_000;
const run = Date.now().toString(36); // a stack can be checked more than once
const OWNER = `smoke-owner-${run}@example.com`;
const REVIEWER = `smoke-reviewer-${run}@example.com`;
const PROJECT = `Smoke project ${run}`;

let browser;
const pages = [];
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

// A browser of its own for one person: separate cookies and storage. Script errors fail the journey that caused them.
async function person(email) {
  const context = await browser.newContext({ baseURL: BASE });
  const page = await context.newPage();
  page.setDefaultTimeout(WAIT_MS);
  page.scriptErrors = [];
  page.on("pageerror", (error) => page.scriptErrors.push(error.message));
  pages.push(page);
  await signIn(page, email);
  return page;
}

async function signIn(page, email) {
  await page.goto("/");
  await page.getByRole("textbox", { name: "Email" }).fill(email);
  await page.getByRole("textbox", { name: "Name" }).fill(email);
  await page.getByRole("button", { name: "Use local development account" }).click();
  await page.getByRole("button", { name: "Sign out" }).waitFor();
}

// Opens one step of the open project and waits until its heading is on screen.
async function step(page, title) {
  await page.getByRole("navigation", { name: "Project steps" }).getByRole("link", { name: title }).click();
  await page.locator("#step-title", { hasText: title }).waitFor();
}

const saved = (page, text) => page.locator(".write-status", { hasText: text }).waitFor();

let owner;
let projectHash;

test("the stack is live and its database schema is ready", async () => {
  const health = await fetch(`${BASE}/health`);
  assert.equal(health.status, 200);
  const ready = await fetch(`${BASE}/ready`);
  assert.deepEqual([ready.status, await ready.json()], [200, { status: "ready", database: "available" }]);
});

test("account: a person signs in, creates a project, and finds it after signing out and in; nobody else can open it", async () => {
  owner = await person(OWNER);
  await owner.getByRole("button", { name: "Create a project" }).click();
  await owner.getByLabel("Project title").fill(PROJECT);
  await owner.locator("#project-form").getByRole("button", { name: "Create project" }).click();
  await owner.locator("#crumb", { hasText: PROJECT }).waitFor();
  projectHash = new URL(owner.url()).hash.replace(/\/[^/]+$/, "");

  await owner.getByRole("button", { name: "Sign out" }).click();
  await owner.getByRole("button", { name: "Use local development account" }).waitFor();
  await signIn(owner, OWNER);
  await owner.locator("#crumb", { hasText: PROJECT }).waitFor();

  const stranger = await person(`smoke-stranger-${run}@example.com`);
  await stranger.goto(`/${projectHash}/overview`);
  await stranger.getByRole("heading", { name: "Create your first research project." }).waitFor();
  const refused = await stranger.request.get(`/api/projects/${projectHash.split("/")[2]}`);
  assert.ok([403, 404].includes(refused.status()), `a stranger got ${refused.status()}`);
});

test("editor: text is saved by itself, survives a reload, and an earlier version can be restored", async () => {
  await step(owner, "Write");
  await owner.getByLabel("New section title").fill("Introduction");
  await owner.getByRole("button", { name: "Add section" }).click();
  const text = owner.getByRole("textbox", { name: "Text of Introduction" });
  await text.click();
  await owner.keyboard.type("Care work is unpaid.");
  await saved(owner, "Saved · version 1");

  await owner.reload();
  await owner.getByText("Care work is unpaid.").first().waitFor();
  await text.click();
  await owner.keyboard.press("Control+End");
  await owner.keyboard.type(" It is also undercounted.");
  await saved(owner, "Saved · version 2");

  await owner.getByRole("tab", { name: "Versions" }).click();
  await owner.getByRole("listitem").filter({ hasText: "Version 1" }).getByRole("button", { name: "Restore" }).click();
  await saved(owner, "Restored version 1 as version 3.");
  assert.equal(await text.innerText(), "Care work is unpaid.");

  await owner.getByRole("tab", { name: "Assistant" }).click();
  await owner.getByRole("button", { name: "Draft this section from its claims" }).waitFor();
  await owner.locator(".write-assistant-results").getByText("Nothing suggested here yet.").waitFor();

  await owner.getByRole("tab", { name: "Numbers" }).click();
  await owner.getByText("No results from a current analysis run.").waitFor();
});

test("gate: a reviewer cannot approve the scope, the owner can, and only then does the project move on", async () => {
  await step(owner, "Scope");
  await owner.getByRole("button", { name: "Add context" }).click();
  await owner.getByLabel("Statement").fill("How is unpaid care work counted?");
  await owner.getByRole("button", { name: "Save context" }).click();
  await owner.getByRole("heading", { name: "How is unpaid care work counted?" }).waitFor();

  const reviewer = await person(REVIEWER);
  await step(owner, "Team");
  await owner.getByRole("button", { name: "Invite member" }).click();
  await owner.locator("#invite-form").getByLabel("Email").fill(REVIEWER);
  await owner.locator("#invite-form").getByLabel("Role").selectOption("reviewer");
  await owner.locator("#invite-form").getByRole("button", { name: "Invite" }).click();
  const pending = owner.locator(".pending-invitations").getByText(REVIEWER);
  await pending.waitFor();

  await reviewer.reload();
  const invitation = reviewer.locator("#invitations").getByText(`invited you to “${PROJECT}” as Reviewer`);
  await invitation.waitFor();
  await reviewer.getByRole("button", { name: "Join project" }).click();
  await reviewer.locator("#crumb", { hasText: PROJECT }).waitFor();
  await invitation.waitFor({ state: "hidden" });
  await owner.reload();
  await owner.locator("#step-title", { hasText: "Team" }).waitFor();
  await owner.locator(".source-locator", { hasText: REVIEWER }).waitFor();
  assert.equal(await pending.count(), 0);

  await step(reviewer, "Approvals");
  const scopeGate = (page) => page.locator(".gate-row").filter({ hasText: "G1" }).first();
  await scopeGate(reviewer).waitFor();
  assert.equal(await reviewer.getByRole("button", { name: "Approve", exact: true }).count(), 0);

  await step(owner, "Scope");
  assert.equal(await owner.getByRole("button", { name: "Move to Scoped" }).count(), 0, "the project cannot move on before the approval");
  await step(owner, "Approvals");
  await scopeGate(owner).getByRole("button", { name: "Approve", exact: true }).click();
  await owner.locator("#confirm-dialog").getByRole("button", { name: "Approve" }).click();
  await owner.getByText("Approved G1").waitFor();

  await step(owner, "Scope");
  await owner.getByRole("button", { name: "Move to Scoped" }).click();
  await owner.locator("#stage-progress-label", { hasText: "Stage 2" }).waitFor();
});

test("no journey raised a script error", () => {
  assert.deepEqual(pages.flatMap((page) => page.scriptErrors), []);
});
