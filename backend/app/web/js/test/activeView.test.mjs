// X.297: late responses and shortcuts act only on the view the person is looking at. Drives the real app.js, with its
// router and steps, against a small DOM and an API whose answers the test can hold back and release in any order.
import test from "node:test";
import assert from "node:assert/strict";

class FakeNode {
  constructor(tag, id = "") {
    Object.assign(this, { tagName: tag, id, children: [], parent: null, dataset: {}, attrs: {}, listeners: {}, className: "", textContent: "", value: "", hidden: false, disabled: false, open: false, inert: false });
    const classes = new Set();
    this.classList = {
      add: (...names) => names.forEach((name) => classes.add(name)),
      remove: (...names) => names.forEach((name) => classes.delete(name)),
      contains: (name) => classes.has(name),
      toggle: (name, on = !classes.has(name)) => (on ? classes.add(name) : classes.delete(name)),
    };
  }
  get isConnected() { return this === page || Boolean(this.parent?.isConnected); }
  append(...nodes) {
    for (const node of nodes) if (node instanceof FakeNode) { node.remove(); node.parent = this; this.children.push(node); }
  }
  prepend(node) { node.remove(); node.parent = this; this.children.unshift(node); }
  remove() {
    if (this.parent) this.parent.children = this.parent.children.filter((child) => child !== this);
    this.parent = null;
  }
  replaceChildren(...nodes) { [...this.children].forEach((child) => child.remove()); this.append(...nodes); }
  replaceChild(fresh, old) { old.replaceWith(fresh); }
  replaceWith(fresh) { const { parent } = this; this.remove(); parent.append(fresh); }
  cloneNode() { return Object.assign(new FakeNode(this.tagName, this.id), { dataset: { ...this.dataset } }); }
  setAttribute(name, value) { this.attrs[name] = value; if (name === "id") this.id = value; }
  getAttribute(name) { return this.attrs[name] ?? null; }
  addEventListener(type, handler) { (this.listeners[type] ??= []).push(handler); }
  removeEventListener(type, handler) { this.listeners[type] = (this.listeners[type] || []).filter((item) => item !== handler); }
  dispatchEvent(event) { (this.listeners[event.type] || []).forEach((handler) => handler(event)); }
  click() { return Promise.all((this.listeners.click || []).map((handler) => handler({ target: this, currentTarget: this }))); }
  closest(selector) { return selector === "[inert]" && this.inert ? this : this.parent?.closest(selector) ?? null; }
  contains(node) { return all(this).includes(node); }
  querySelectorAll(selector) {
    if (selector === "dialog[open]") return all(this).filter((node) => node.tagName === "dialog" && node.open);
    return selector.startsWith("#") ? all(this).filter((node) => node.id === selector.slice(1)) : [];
  }
  // The page's own elements (index.html) are made the first time they are asked for.
  querySelector(selector) {
    const [found] = this.querySelectorAll(selector);
    if (found || this !== page || selector.includes("[")) return found ?? null;
    const node = new FakeNode(selector.endsWith("-dialog") ? "dialog" : "div", selector.replace(/^[#.]/, ""));
    this.append(node);
    return node;
  }
  showModal() { this.open = true; }
  close() { this.open = false; this.dispatchEvent({ type: "close" }); }
  reset() {}
  focus() {}
  hidePopover() { this.open = false; }
}
const all = (node) => node.children.flatMap((child) => [child, ...all(child)]);
const text = (node) => [node, ...all(node)].map((item) => item.textContent).join(" ");
const byText = (node, label) => all(node).find((item) => item.textContent === label);

const page = new FakeNode("body");
globalThis.document = Object.assign(new FakeNode("document"), {
  body: page,
  documentElement: Object.assign(new FakeNode("html"), { style: {} }), // read by the editor bundle
  createElement: (tag) => new FakeNode(tag),
  createTextNode: (value) => Object.assign(new FakeNode("#text"), { textContent: value }),
  querySelector: (selector) => page.querySelector(selector),
  querySelectorAll: (selector) => page.querySelectorAll(selector),
});
const bus = new FakeNode("window");
globalThis.window = Object.assign(bus, {
  location: { hash: "" },
  matchMedia: () => ({ matches: true, addEventListener() {} }),
  setTimeout: () => 0,
  clearTimeout() {},
  RaTheme: { page: { available: () => [] } },
});
globalThis.localStorage = { getItem: () => null, setItem() {} };
globalThis.location = window.location;

const PROJECTS = [{ id: "a", title: "Project A" }, { id: "b", title: "Project B" }];
const QUEUE = {
  items: ["s1", "s2", "s3"].map((id) => ({ source_id: id, title: `Record ${id}`, authors: [] })),
  counts: {}, pending: 3, locked: false,
};
const INVITATIONS = [{ id: "i", project_id: "c", project_title: "Project C", role: "reviewer", invited_by: "Ada" }];
const LISTS = /\/(gates|context|seeds|sources|research-runs|artifacts|objectives|decisions|notes|claims|audit)$/;

let sent = [];
let held = [];
// Requests whose path matches wait until the returned function is called.
function hold(pattern) {
  const gate = { pattern };
  gate.wait = new Promise((resolve) => { gate.release = resolve; });
  held.push(gate);
  return async () => { gate.release(); await settle(); };
}
const settle = () => new Promise((resolve) => setTimeout(resolve, 15));

function answer(path) {
  if (path === "/api/auth/me") return { id: "u", email: "u@example.org" };
  if (path === "/api/projects") return PROJECTS;
  if (path === "/api/invitations") return INVITATIONS;
  const project = PROJECTS.find((item) => path === `/api/projects/${item.id}`);
  if (project) return project;
  if (path.endsWith("/members")) return [{ user_id: "u", role: "owner" }];
  if (path.endsWith("/stage")) return { stage: "screened", next: [], chain: [] };
  if (path.endsWith("/screening/queue")) return structuredClone(QUEUE);
  if (path.endsWith("/agreement")) return { n: 0, conflicts: [] };
  if (path === "/api/privacy/processors") return { notice: "", processors: [] };
  if (path === "/api/connectors") return [];
  return LISTS.test(path) ? [] : {};
}
globalThis.fetch = async (url, options = {}) => {
  const path = url.split("?")[0];
  if (options.method) sent.push(`${options.method} ${path}`);
  await held.find((gate) => gate.pattern.test(url))?.wait;
  return { ok: true, status: 200, text: async () => JSON.stringify(answer(path)) };
};

const go = (hash) => { window.location.hash = hash; bus.dispatchEvent({ type: "hashchange" }); };
const press = (key) => (document.listeners.keydown || []).slice().forEach((handler) => handler({ key, preventDefault() {} }));
const decisions = () => sent.filter((line) => line.endsWith("/screening/decisions"));
const $ = (selector) => page.querySelector(selector);

await import("../../app.js");
const { renderInvitations } = await import("../invitations.js");
await settle();

async function open(hash) {
  held = [];
  go("#/inbox");
  await settle();
  go(hash);
  await settle();
  sent = [];
}

test("the project asked for last is shown, whichever response arrives last", async () => {
  await open("#/inbox");
  const releaseA = hold(/^\/api\/projects\/a$/);
  go("#/p/a/screen");
  go("#/p/b/screen");
  await settle();
  await releaseA();
  assert.equal($("#crumb").textContent, "Project B");
  assert.ok(all($("#step-rail")).filter((node) => node.href).every((node) => node.href.startsWith("#/p/b/")));
  press("m");
  assert.deepEqual(decisions(), ["POST /api/projects/b/screening/decisions"]);
});

test("an invitation waits above every view, and joining opens its project", async () => {
  await open("#/inbox");
  const notice = $("#invitations");
  assert.equal(notice.hidden, false);
  assert.match(text(notice), /Ada invited you to “Project C” as Reviewer/);

  PROJECTS.push({ id: "c", title: "Project C" });
  INVITATIONS.length = 0;
  await byText(notice, "Join project").click();
  assert.deepEqual(sent.filter((line) => line.includes("invitations")), ["POST /api/projects/c/members/invitations/i/accept"]);
  assert.equal(window.location.hash, "#/p/c/overview");
  assert.equal(notice.hidden, true);
  PROJECTS.pop();
});

test("an invitation is declined only after confirming", async () => {
  await open("#/inbox");
  INVITATIONS.push({ id: "j", project_id: "c", project_title: "Project C", role: "reviewer", invited_by: "Ada" });
  const notice = new FakeNode("section");
  await renderInvitations(notice, { isCurrent: () => true, onJoined: () => assert.fail("declining must not join") });

  const kept = byText(notice, "Decline").click();
  $("#confirm-dialog").close();
  await kept;
  assert.deepEqual(sent, []);

  const declined = byText(notice, "Decline").click();
  INVITATIONS.length = 0;
  await $("#confirm-ok").click();
  await declined;
  assert.deepEqual(sent, ["POST /api/projects/c/members/invitations/j/decline"]);
  assert.equal(notice.hidden, true);
});

test("a project whose summary arrives after opening the Inbox or Privacy stays closed", async () => {
  for (const [hash, view] of [["#/inbox", "#inbox-view"], ["#/privacy", "#privacy-view"]]) {
    await open("#/inbox");
    const release = hold(/^\/api\/projects\/a\/gates/);
    go("#/p/a/screen");
    await settle();
    go(hash);
    await release();
    assert.equal($(view).hidden, false, hash);
    for (const id of ["#step-content", "#idea-button", "#assistant-button", "#memory-sidebar"]) assert.equal($(id).hidden, true, `${hash} ${id}`);
  }
});

test("a refresh still in flight does not reopen the project that was left", async () => {
  await open("#/p/a/team");
  const release = hold(/^\/api\/projects\/a\/gates/);
  press("Escape");
  $("#idea-form").elements = { content: { value: "x" } };
  $("#idea-form").querySelector = () => new FakeNode("button");
  $("#idea-form").dispatchEvent({ type: "submit", preventDefault() {}, currentTarget: $("#idea-form") });
  await settle();
  go("#/inbox");
  await release();
  assert.equal($("#step-content").hidden, true);
  assert.equal($("#memory-sidebar").hidden, true);
  assert.equal($("#crumb").textContent, "Inbox");
});

test("screening keys work on the queue and stop once the person is on the Inbox, Privacy or another step", async () => {
  for (const hash of ["#/inbox", "#/privacy", "#/p/a/search"]) {
    await open("#/p/a/screen");
    press("m");
    await settle();
    assert.equal(decisions().length, 1, "the key works while the queue is on screen");
    go(hash);
    press("m");
    await settle();
    press("m");
    await settle();
    assert.equal(decisions().length, 1, hash);
  }
});

test("a queue that loads after the person left brings back neither its controls nor its keys", async () => {
  await open("#/inbox");
  const release = hold(/\/screening\/queue/);
  go("#/p/a/screen");
  await settle();
  go("#/p/a/search");
  await release();
  assert.equal(byText($("#step-body"), "Maybe (M)"), undefined);
  press("m");
  assert.deepEqual(decisions(), []);
});

test("changing the screening stage twice quickly shows the stage chosen last", async () => {
  await open("#/p/a/screen");
  const stages = () => all($("#step-body")).find((node) => node.attrs["aria-label"] === "Screening stage");
  const release = hold(/stage=full_text/);
  const select = stages();
  for (const stage of ["full_text", "title_abstract"]) {
    select.value = stage;
    select.dispatchEvent({ type: "change" });
  }
  await settle();
  await release();
  assert.equal(stages().children.find((option) => option.selected).attrs.value, "title_abstract");
});

test("the Figures screen is offered only when the server says research figures are on", async () => {
  const offered = () => all($("#step-rail")).some((node) => node.href === "#/p/a/figures");
  await open("#/p/a/figures");
  assert.equal(offered(), false);
  assert.equal($("#step-title").textContent, "Overview");
  document.documentElement.dataset.researchFigures = "on";
  await open("#/p/a/figures");
  assert.equal(offered(), true);
  assert.equal($("#step-title").textContent, "Figures");
  delete document.documentElement.dataset.researchFigures;
});

test("screening keys do nothing behind an open drawer", async () => {
  await open("#/p/a/screen");
  const body = $("#step-body");
  body.inert = true;
  press("m");
  assert.deepEqual(decisions(), []);
  body.inert = false;
  press("m");
  assert.equal(decisions().length, 1);
});

test("an open reason or gate dialog closes with its view, and the person's own note stays open", async () => {
  await open("#/p/a/screen");
  press("i");
  $("#reject-dialog").showModal();
  $("#capture-dialog").showModal();
  assert.equal(page.querySelectorAll("dialog[open]").length, 3);
  go("#/p/b/screen");
  assert.deepEqual(page.querySelectorAll("dialog[open]").map((dialog) => dialog.id), ["capture-dialog"]);
  $("#capture-dialog").close();
  await settle();
});

test("leaving the queue stops a bulk decision and says how many were recorded", async () => {
  await open("#/p/a/screen");
  for (const box of all($("#step-body")).filter((node) => node.type === "checkbox")) {
    box.checked = true;
    box.dispatchEvent({ type: "change" });
  }
  const release = hold(/\/screening\/decisions$/);
  byText($("#step-body"), "Mark Maybe").click();
  await settle();
  go("#/inbox");
  await release();
  assert.equal(decisions().length, 1);
  assert.match($("#toast").textContent, /^1 of 3 recorded, then stopped/);
});

test("the search dialog does not open over another view when its databases load late", async () => {
  await open("#/inbox");
  const release = hold(/^\/api\/connectors/);
  const { default: search } = await import("../steps/search.js");
  const root = new FakeNode("div");
  page.append(root);
  const ctx = { project: { id: "a" }, canWrite: true, summary: { searches: { searches: [], pending: [] }, gates: [] }, cache: { connectors: [] } };
  await search.render(root, ctx);
  ctx.cache.connectors = null;
  byText(root, "New search").click();
  root.remove();
  await release();
  assert.equal($("#search-dialog").open, false);
});

test("a late activity page does not add one project's events to another's list", async () => {
  const { default: activity } = await import("../steps/activity.js");
  const events = (id) => Array.from({ length: 50 }, () => ({ action: `event-of-${id}`, actor: "u", payload: {} }));
  const original = globalThis.fetch;
  const waiting = {};
  globalThis.fetch = async (url, options) => {
    const [, id] = url.match(/projects\/(\w)\/audit/) || [];
    if (!id) return original(url, options);
    if (id === "a") await new Promise((resolve) => { waiting.a = resolve; });
    return { ok: true, status: 200, text: async () => JSON.stringify(events(id)) };
  };
  const show = (id) => {
    const root = new FakeNode("div");
    page.append(root);
    return { root, done: activity.render(root, { project: { id }, summary: {} }).catch(() => {}) };
  };
  show("a");
  const b = show("b");
  await b.done;
  await settle();
  waiting.a();
  await settle();
  await byText(b.root, "Load more").click();
  globalThis.fetch = original;
  assert.match(text(b.root), /event-of-b/);
  assert.doesNotMatch(text(b.root), /event-of-a/);
});
