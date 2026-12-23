// The AI "How to proceed" control (X.233.6): on Overview as well as Evidence, shows the answer with its model and
// prompt, and shows a refusal instead of failing silently.
import test from "node:test";
import assert from "node:assert/strict";

class FakeNode {
  constructor(tag) { this.tagName = tag; this.children = []; this.dataset = {}; this.className = ""; this.textContent = ""; this.listeners = {}; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  addEventListener(type, handler) { this.listeners[type] = handler; }
  setAttribute(name, value) { this[name] = value; }
}
globalThis.document = { createElement: (tag) => new FakeNode(tag), createTextNode: (text) => Object.assign(new FakeNode("#text"), { textContent: text }) };

const { aiCoachControl } = await import("../steps/frame.js");
const overview = (await import("../steps/overview.js")).default;
const walk = (node) => [node, ...node.children.filter((child) => child instanceof FakeNode).flatMap(walk)];
const textOf = (node) => walk(node).map((item) => item.textContent).join(" ");
const askButton = (root) => walk(root).find((node) => node.tagName === "button" && node.textContent === "Explain with AI");
const ctx = { project: { id: "p1" }, summary: { stage: { stage: "extracted", next: [], suggestions: [] }, sources: [], gates: [] }, cache: { guide: { stages: {} } }, navigate() {} };

function reply(status, body) {
  globalThis.fetch = async (path, options) => {
    reply.last = { path, options };
    return { ok: status < 400, status, text: async () => JSON.stringify(body) };
  };
}

test("the explanation is shown with its model and prompt version", async () => {
  reply(200, { explanation: "Verify the extraction.", actions: [{ condition_id: "EC-5.1", text: "Review it." }], model_id: "local-model", prompt_version: "stage_coach@2" });
  const box = aiCoachControl(ctx);
  await askButton(box).listeners.click();
  assert.equal(reply.last.path, "/api/projects/p1/stage/coach");
  assert.equal(reply.last.options.method, "POST");
  const text = textOf(box);
  assert.match(text, /Verify the extraction/);
  assert.match(text, /EC-5\.1: Review it\./);
  assert.match(text, /local-model \(stage_coach@2\)/);
});

test("coach links to the actual stage condition, not a destination from model text", async () => {
  const condition = { id: "EC-4.1", message: "G3 is pending", fix: "Screening: approve G3" };
  const box = aiCoachControl({ ...ctx, summary: { stage: { next: [{ conditions: [condition] }] } } });
  reply(200, { explanation: "Review", actions: [{ condition_id: condition.id, text: "https://example.org" }] });
  await askButton(box).listeners.click();
  assert.match(textOf(box), /G3 is pending/);
  assert.deepEqual(walk(box).filter((n) => n.tagName === "a").map((n) => n.href), ["#/p/p1/approvals"]);
});

test("a refusal such as AI being off is shown, and the button works again", async () => {
  reply(409, { detail: "AI is turned off for this project." });
  const box = aiCoachControl(ctx);
  const button = askButton(box);
  await button.listeners.click();
  assert.match(textOf(box), /AI is turned off for this project/);
  assert.notEqual(button.disabled, true);
});

test("the Overview offers the AI explanation, not only the Evidence step", async () => {
  const root = new FakeNode("main");
  await overview.render(root, ctx);
  assert.ok(askButton(root), "Explain with AI button on Overview");
});
